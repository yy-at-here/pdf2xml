#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/report.py -- 書き出し（M3）: manual-todo.md / report.json / report.md。

Python 3.8 / stdlib のみ。仕様 docs/specs/review-tool.md §8（M3）、
docs/specs/review-data-marks.md（書き出しファイルの形式の節）。

* :func:`build_report`         -- フェーズ別・カテゴリ別・出所別・確信度帯別の集計と承認率。
* :func:`compute_manual_todo`  -- 要手修正・拒否だが機械チェックで未解決・未決のマークの一覧。
* :func:`render_report_markdown` / :func:`render_manual_todo_markdown` -- Markdown 化。

このモジュールは実行ディレクトリを**読むだけ**（marks.json/decisions.jsonl/manifest.json/
base.musicxml）。書き込みは呼び出し側（``bin/review_export.py``）が行う。
"""

import datetime
import os

from .apply import (
    ApplyError, base_path_for, fold_decisions, load_decisions, load_manifest,
    load_marks, manifest_part_names, run_paths,
)
from .score import Score

#: 承認率の分母に入れる状態（仕様: 承認 ÷ (承認+拒否+要手修正)。pending は入れない）。
_RATE_STATES = ("approved", "rejected", "manual")
_ALL_STATES = ("approved", "rejected", "manual", "pending")

#: 出所の全語彙（仕様 §4.2）。AI 提案付き = 提案を AI が作った出所（hint も含む）。
AI_PROPOSED_SOURCES = ("ai", "ai+rule", "hint")

#: カテゴリの全語彙（仕様 §4.2）。report の byCategory はこの順で出す
#: （データに出てこないカテゴリは 0 件のまま載る。順序が安定するので diff が読みやすい）。
CATEGORY_ORDER = (
    "time-signature", "key-signature", "clef", "measure-split", "measure-merge",
    "measure-extra", "pitch", "accidental", "duration", "dot", "tie", "tuplet",
    "note-missing", "note-extra", "rest", "voice", "structure-suspect", "other",
)

SOURCE_ORDER = ("rule", "ai", "ai+rule", "hint")

CONFIDENCE_BANDS = ("<0.5", "0.5-0.8", ">=0.8", "unknown")


# --------------------------------------------------------------------------- 読み込み

def _load_phase(run_dir, phase):
    paths = run_paths(run_dir, phase)
    marks = load_marks(paths["marks"])
    decisions = load_decisions(paths["decisions"])
    return marks, decisions


def _cells_of(mark):
    """マークの scope が掛かる ``[(part_id, idx), ...]``。"""
    sc = mark.get("scope") or {}
    parts = sc.get("parts") or []
    lo = int(sc.get("from", 0))
    hi = int(sc.get("to", lo))
    return [(pid, i) for pid in parts for i in range(lo, hi + 1)]


def _confidence_band(confidence):
    if confidence is None:
        return "unknown"
    if confidence < 0.5:
        return "<0.5"
    if confidence < 0.8:
        return "0.5-0.8"
    return ">=0.8"


def _new_tally():
    return {"count": 0, "approved": 0, "rejected": 0, "manual": 0, "pending": 0}


def _add_to_tally(tally, state):
    tally["count"] += 1
    tally[state] = tally.get(state, 0) + 1


def approval_rate(tally):
    """承認 / (承認+拒否+要手修正)。分母が 0 なら ``None``。"""
    denom = sum(tally.get(s, 0) for s in _RATE_STATES)
    if denom == 0:
        return None
    return tally.get("approved", 0) / denom


def _tally_by(marks, states, key_fn, key_order=None):
    out = {}
    if key_order:
        for k in key_order:
            out[k] = _new_tally()
    for m in marks:
        key = key_fn(m)
        if key not in out:
            out[key] = _new_tally()
        state = states.get(m.get("id"), "pending")
        _add_to_tally(out[key], state)
    return out


def _notes_list(decisions, phase):
    out = []
    for row in decisions:
        note = row.get("note")
        if not note:
            continue
        out.append({"phase": phase, "mark": row.get("mark"),
                    "action": row.get("action"), "note": note, "ts": row.get("ts")})
    return out


# --------------------------------------------------------------------------- report.json

def build_report(run_dir):
    """フェーズ別・カテゴリ別・出所別・確信度帯別の集計 + 承認率。読むだけ。"""
    phase1_marks, phase1_decisions = _load_phase(run_dir, 1)
    phase2_marks, phase2_decisions = _load_phase(run_dir, 2)

    states = {}
    states.update(fold_decisions(phase1_decisions))
    states.update(fold_decisions(phase2_decisions))

    all_marks = list(phase1_marks) + list(phase2_marks)

    totals = _new_tally()
    for m in all_marks:
        _add_to_tally(totals, states.get(m.get("id"), "pending"))

    ai_marks = [m for m in all_marks if m.get("source") in AI_PROPOSED_SOURCES]
    ai_totals = _new_tally()
    for m in ai_marks:
        _add_to_tally(ai_totals, states.get(m.get("id"), "pending"))

    by_phase = _tally_by(all_marks, states, lambda m: m.get("phase") or "?")
    by_category = _tally_by(all_marks, states, lambda m: m.get("category") or "other",
                            key_order=CATEGORY_ORDER)
    by_source = _tally_by(all_marks, states, lambda m: m.get("source") or "?",
                          key_order=SOURCE_ORDER)
    by_confidence = _tally_by(all_marks, states,
                              lambda m: _confidence_band(m.get("confidence")),
                              key_order=CONFIDENCE_BANDS)

    notes = _notes_list(phase1_decisions, 1) + _notes_list(phase2_decisions, 2)
    notes.sort(key=lambda n: (n.get("ts") or "", n.get("mark") or ""))

    return {
        "generatedAt": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run": run_dir,
        "markCount": len(all_marks),
        "totals": totals,
        "approvalRate": approval_rate(totals),
        "aiProposed": ai_totals,
        "aiProposedApprovalRate": approval_rate(ai_totals),
        "byPhase": by_phase,
        "byCategory": by_category,
        "bySource": by_source,
        "byConfidenceBand": by_confidence,
        "notes": notes,
    }


def _fmt_rate(rate):
    return "-" if rate is None else "%.1f%%" % (rate * 100)


def _render_tally_table(title, tally_by_key, key_order=None):
    keys = list(key_order) if key_order else sorted(tally_by_key)
    keys = [k for k in keys if k in tally_by_key] + \
        [k for k in tally_by_key if key_order and k not in key_order]
    lines = ["### %s" % title, "",
            "| | 件数 | 承認 | 拒否 | 要手修正 | 未決 | 承認率 |",
            "|---|---:|---:|---:|---:|---:|---:|"]
    for key in keys:
        t = tally_by_key[key]
        lines.append("| %s | %d | %d | %d | %d | %d | %s |" % (
            key, t["count"], t["approved"], t["rejected"], t["manual"],
            t["pending"], _fmt_rate(approval_rate(t))))
    lines.append("")
    return "\n".join(lines)


def render_report_markdown(report):
    lines = [
        "# レビュー結果レポート",
        "",
        "生成: %s　対象: `%s`" % (report["generatedAt"], report["run"]),
        "",
        "全マーク数: **%d**　承認率（承認 ÷ (承認+拒否+要手修正)）: **%s**"
        % (report["markCount"], _fmt_rate(report["approvalRate"])),
        "",
        "AI 提案付きマーク（source: ai / ai+rule / hint）に限った承認率: **%s**"
        "（件数 %d。人の目による精度の実測値）"
        % (_fmt_rate(report["aiProposedApprovalRate"]), report["aiProposed"]["count"]),
        "",
        _render_tally_table("全体", {"all": report["totals"]}),
        _render_tally_table("フェーズ別", report["byPhase"]),
        _render_tally_table("カテゴリ別", report["byCategory"], CATEGORY_ORDER),
        _render_tally_table("出所別", report["bySource"], SOURCE_ORDER),
        _render_tally_table("確信度帯別", report["byConfidenceBand"], CONFIDENCE_BANDS),
    ]
    notes = report.get("notes") or []
    lines.append("### 決定に付いたメモ")
    lines.append("")
    if notes:
        lines.append("| phase | mark | action | note |")
        lines.append("|---|---|---|---|")
        for n in notes:
            lines.append("| %s | %s | %s | %s |" % (
                n.get("phase"), n.get("mark"), n.get("action"),
                (n.get("note") or "").replace("|", "\\|")))
    else:
        lines.append("(なし)")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- manual-todo.md

def _display_score(run_dir):
    """小節番号（freeze 後の number）を引くための Score。取れなければ ``None``。"""
    try:
        path = base_path_for(run_dir, 2)
        return Score.load(path)
    except (ApplyError, IOError, OSError):
        return None


def _measure_number(sc, part_id, idx):
    if sc is None:
        return None
    try:
        return sc.measure(part_id, idx).get("number")
    except (KeyError, IndexError):
        return None


def _page_system_for_idx(systems, idx):
    for s in systems:
        if s.get("idxFrom") <= idx <= s.get("idxTo"):
            return s.get("sheet"), s.get("system")
    return None, None


def _still_flagged_by_rule(mark, marks_by_cell, states):
    """``mark`` の掛かるセルに、``rule``/``ai+rule`` 出所の**別の**マークがあり、
    それがまだ承認されていない（＝機械チェックの指摘が解消されていない）かどうか。"""
    for cell in _cells_of(mark):
        for other in marks_by_cell.get(cell, []):
            if other.get("id") == mark.get("id"):
                continue
            if other.get("source") not in ("rule", "ai+rule"):
                continue
            if states.get(other.get("id"), "pending") != "approved":
                return True
    return False


def _decision_note(mark_id, decisions_by_mark):
    rows = decisions_by_mark.get(mark_id) or []
    for row in reversed(rows):  # 最後に付いた note を優先
        if row.get("note"):
            return row["note"]
    return None


def _decisions_by_mark(decisions):
    out = {}
    for row in decisions:
        out.setdefault(row.get("mark"), []).append(row)
    return out


def compute_manual_todo(run_dir):
    """要手修正・拒否だが機械チェックで未解決・未決のマークの一覧。

    各要素は 1 マーク × 1 セル（スタックスコープなら掛かるセルの数だけ展開する）。
    ``bucket``: ``"manual"`` / ``"rejected-flagged"`` / ``"pending"``。
    """
    manifest = load_manifest(run_dir)
    part_names = manifest_part_names(manifest)
    systems = manifest.get("systems") or []
    sc = _display_score(run_dir)

    phase1_marks, phase1_decisions = _load_phase(run_dir, 1)
    phase2_marks, phase2_decisions = _load_phase(run_dir, 2)
    states = {}
    states.update(fold_decisions(phase1_decisions))
    states.update(fold_decisions(phase2_decisions))
    decisions_by_mark = {}
    decisions_by_mark.update(_decisions_by_mark(phase1_decisions))
    for k, v in _decisions_by_mark(phase2_decisions).items():
        decisions_by_mark.setdefault(k, []).extend(v)

    marks_with_phase = [(m, 1) for m in phase1_marks] + [(m, 2) for m in phase2_marks]

    marks_by_cell = {}
    for m, _phase_no in marks_with_phase:
        for cell in _cells_of(m):
            marks_by_cell.setdefault(cell, []).append(m)

    items = []
    for m, phase_no in marks_with_phase:
        state = states.get(m.get("id"), "pending")
        if state == "manual":
            bucket = "manual"
        elif state == "rejected":
            if not _still_flagged_by_rule(m, marks_by_cell, states):
                continue
            bucket = "rejected-flagged"
        elif state == "pending":
            bucket = "pending"
        else:  # approved -- 手を加える必要はない
            continue
        note = _decision_note(m.get("id"), decisions_by_mark)
        for pid, idx in _cells_of(m):
            page, system = _page_system_for_idx(systems, idx)
            items.append({
                "bucket": bucket, "phase": phase_no, "markId": m.get("id"),
                "part": pid, "partName": part_names.get(pid, pid),
                "idx": idx, "number": _measure_number(sc, pid, idx),
                "page": page, "system": system,
                "category": m.get("category"), "reason": m.get("reason"),
                "note": note,
            })

    items.sort(key=lambda it: (
        it["page"] if it["page"] is not None else 10 ** 9,
        it["system"] if it["system"] is not None else 10 ** 9,
        it["idx"], it["part"]))
    return items


_BUCKET_LABEL = {
    "manual": "要手修正", "rejected-flagged": "拒否×機械チェック未解決", "pending": "未決",
}


def render_manual_todo_markdown(items, run_dir):
    counts = {"manual": 0, "rejected-flagged": 0, "pending": 0}
    for it in items:
        counts[it["bucket"]] = counts.get(it["bucket"], 0) + 1

    lines = [
        "# 要手修正チェックリスト",
        "",
        "対象: `%s`" % run_dir,
        "",
        "全 %d 件（要手修正 %d、拒否×機械チェック未解決 %d、未決 %d）"
        % (len(items), counts["manual"], counts["rejected-flagged"], counts["pending"]),
        "",
        "MuseScore で直す際は、小節番号（freeze 後の number。弱起 = 0）と idx の"
        "両方を載せています。ページ→段→小節→パートの順です。",
        "",
    ]
    if not items:
        lines.append("(残っている項目はありません)")
        lines.append("")
        return "\n".join(lines)

    for it in items:
        page = "p.%s" % it["page"] if it["page"] is not None else "p.?"
        system = "段 %s" % it["system"] if it["system"] is not None else "段 ?"
        number = it["number"] if it["number"] is not None else "?"
        measure = "m.%s(idx %d)" % (number, it["idx"])
        bits = ["[%s]" % _BUCKET_LABEL.get(it["bucket"], it["bucket"]),
               page, system, measure, it["partName"],
               "—", it["category"] or "other",
               "—", it["reason"] or ""]
        line = "- [ ] " + " ".join(str(b) for b in bits)
        if it["note"]:
            line += " — メモ: %s" % it["note"]
        lines.append(line)
    lines.append("")
    return "\n".join(lines)
