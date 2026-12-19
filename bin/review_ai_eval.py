#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_ai_eval.py -- AI 校正レビュー（フェーズ 1/2）の採点。

Python 3.8 / stdlib のみ。``review_ai.py run --tag NAME``（または ``resynth``）の結果
（``<run>/phase{1,2}/ai-runs/<tag>/marks.json`` と ``meta.json``）を、正解ファイルと
突き合わせて検出率・提案の一致率・カテゴリ/パート/certainty 別の内訳・呼び出しあたりの
時間とコストを出す。

正解ファイルの形式（フェーズ2、既定）::

    {"cells": {"P3:7": {"attributes": {...}, "voices": {...}, "certainty": "high"}}}

（CellContent + certainty。``midAttributes`` は省略可）

フェーズ1（``--phase 1``）では同じファイル形式のうち ``attributes``/``midAttributes``
だけを見る（``voices`` は比較しない）。

Usage::

    python3 bin/review_ai_eval.py --run runs/korngold_quartet/p1-4 \\
        --tag smoke --truth path/to/truth.json [--phase 1|2] [--idx 0-12] [--out eval.json]

**出力**: 巨大な詳細 JSON（セルごとの全フィールド）は stdout には出さず、
``--out FILE``（既定 ``<run>/phase{1,2}/ai-runs/<tag>/eval.json``）に書く。
stdout には Markdown の要約表と、セルごとの 1 行一覧
（cell / 正誤 / マーク有無 / カテゴリ / 完全一致 / 部分一致）だけを出す。

フェーズ2の同値判定（提案が正解と一致するか）は ``review.evtext.diff_cell_content`` /
``review.ai.synthesize_marks`` が使うのと同じ関数を使う。フェーズ1は
``review.ai_structure.synthesize_system_marks`` が使う ``attributes``/``midAttributes``
の比較関数を使う。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root -> review/

from review import ai as ai_mod                                        # noqa: E402
from review import ai_structure as struct_mod                          # noqa: E402
from review import evtext                                              # noqa: E402


def load_truth(path):
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    return doc.get("cells") or {}


def truth_cell_content(entry):
    return {
        "attributes": entry.get("attributes") or {},
        "midAttributes": entry.get("midAttributes") or [],
        "voices": entry.get("voices") or {},
    }


def _read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _marks_by_cell(marks):
    out = {}
    for m in marks:
        sc = m.get("scope") or {}
        for pid in sc.get("parts") or []:
            for i in range(sc.get("from", 0), sc.get("to", sc.get("from", 0)) + 1):
                out.setdefault("%s:%d" % (pid, i), []).append(m)
    return out


def event_agreement_ratio(truth_content, proposal_content):
    """声部をまたいだイベント単位の一致率（``align_for_diff`` の 'eq' の割合）。"""
    tv = (truth_content or {}).get("voices") or {}
    pv = (proposal_content or {}).get("voices") or {}
    total_truth = sum(len(v) for v in tv.values())
    if total_truth == 0:
        return 1.0 if sum(len(v) for v in pv.values()) == 0 else 0.0
    matched = 0
    for voice in set(tv) | set(pv):
        t_evs = sorted(tv.get(voice) or [], key=lambda e: evtext.parse_frac(e["onset"]))
        p_evs = sorted(pv.get(voice) or [], key=lambda e: evtext.parse_frac(e["onset"]))
        ops = evtext.align_for_diff(t_evs, p_evs)
        matched += sum(1 for op, _oi, _nj, _c in ops if op == "eq")
    return matched / float(total_truth)


def _is_tie_only_diff(diff):
    """``diff_cell_content`` の結果が「タイの差だけ」かどうか（空 diff は False 扱い
    ＝呼び出し側で「そもそも差が無い」場合と区別すること）。"""
    if not diff:
        return False
    for changes in diff.values():
        for ch in changes:
            if ch["category"] != "tie":
                return False
    return True


# --------------------------------------------------------------------------- フェーズ1（構造）採点

def _attrs_equal(a, b):
    a, b = a or {}, b or {}
    return ((a.get("time"), a.get("timeSymbol"), a.get("key"), a.get("clef"))
            == (b.get("time"), b.get("timeSymbol"), b.get("key"), b.get("clef")))


def _mid_equal(a, b):
    """``midAttributes`` の一致判定。``index`` は位置のヒントであって内容ではないので
    比較から外す（docs/specs/review-data-marks.md §2.2）。"""
    def norm(mid):
        return sorted(tuple(sorted((k, v) for k, v in (m or {}).items() if k != "index"))
                      for m in (mid or []))
    return norm(a) == norm(b)


def _structure_field_agreement(a, b):
    """``attributes`` の4項目 + ``midAttributes`` のうち一致した割合（0..1）。"""
    a = a or {}
    total = 0
    matched = 0
    for field in ("time", "timeSymbol", "key", "clef"):
        total += 1
        if a.get(field) == (b or {}).get(field):
            matched += 1
    total += 1
    if _mid_equal(a.get("midAttributes"), (b or {}).get("midAttributes")):
        matched += 1
    return matched / float(total)


def evaluate_structure(run_dir, tag, truth_cells, idx_filter=None):
    """フェーズ1（構造）の採点行を作る。``truth_cells`` の各エントリの
    ``attributes``/``midAttributes`` だけを見る（``voices`` は比較しない）。"""
    ctx = struct_mod.StructureAiContext(run_dir, tag, model="n/a")
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"), {"marks": []})
    marks_by_cell = _marks_by_cell(marks_doc.get("marks") or [])

    rows = []
    for cell_key, entry in sorted(truth_cells.items()):
        pid, _, idx_s = cell_key.partition(":")
        try:
            idx = int(idx_s)
        except ValueError:
            continue
        if idx_filter is not None and idx not in idx_filter:
            continue
        if pid not in ctx.part_ids or idx >= ctx.sc.measure_count(pid):
            continue
        base_content = ctx.sc.cell_content(pid, idx)
        truth_attrs = entry.get("attributes") or {}
        truth_mid = entry.get("midAttributes") or []
        is_wrong = not (_attrs_equal(base_content["attributes"], truth_attrs)
                        and _mid_equal(base_content["midAttributes"], truth_mid))
        cell_marks = marks_by_cell.get(cell_key) or []
        has_mark = bool(cell_marks)
        prop_marks = [m for m in cell_marks
                     if ((m.get("proposal") or {}).get("measures") or {}).get(pid)]
        has_proposal_mark = bool(prop_marks)
        category = (prop_marks[0]["category"] if prop_marks
                   else (cell_marks[0]["category"] if cell_marks else None))
        exact = None
        partial = None
        if is_wrong:
            if prop_marks:
                proposed = prop_marks[0]["proposal"]["measures"][pid][0]
                proposed_attrs = proposed.get("attributes") or {}
                proposed_mid = proposed.get("midAttributes") or []
            else:
                proposed_attrs = base_content["attributes"]
                proposed_mid = base_content["midAttributes"]
            if prop_marks:
                exact = (_attrs_equal(proposed_attrs, truth_attrs)
                        and _mid_equal(proposed_mid, truth_mid))
                # attributes の4項目 + midAttributes、計5項目の一致率（0..1）。
                truth_merged = dict(truth_attrs)
                truth_merged["midAttributes"] = truth_mid
                proposed_merged = dict(proposed_attrs)
                proposed_merged["midAttributes"] = proposed_mid
                partial = _structure_field_agreement(truth_merged, proposed_merged)
        rows.append({
            "cell": cell_key, "part": pid, "idx": idx,
            "certainty": entry.get("certainty") or "unknown",
            "isWrong": is_wrong, "hasMark": has_mark,
            "hasProposalMark": has_proposal_mark, "category": category,
            "exactMatch": exact, "partialMatch": partial, "tieOnlyMismatch": False,
        })
    return rows, marks_doc


def evaluate(run_dir, tag, truth_cells, idx_filter=None):
    ctx = ai_mod.AiContext(run_dir, tag, mode="verify", model="n/a", guides=False)
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"), {"marks": []})
    marks_by_cell = _marks_by_cell(marks_doc.get("marks") or [])

    rows = []
    for cell_key, entry in sorted(truth_cells.items()):
        pid, _, idx_s = cell_key.partition(":")
        try:
            idx = int(idx_s)
        except ValueError:
            continue
        if idx_filter is not None and idx not in idx_filter:
            continue
        if pid not in ctx.part_ids or idx >= ctx.sc.measure_count(pid):
            continue
        base_content = ctx.sc.cell_content(pid, idx)
        truth_content = truth_cell_content(entry)
        is_wrong = bool(evtext.diff_cell_content(base_content, truth_content))
        cell_marks = marks_by_cell.get(cell_key) or []
        has_mark = bool(cell_marks)
        prop_marks = [m for m in cell_marks
                     if ((m.get("proposal") or {}).get("measures") or {}).get(pid)]
        has_proposal_mark = bool(prop_marks)
        category = (prop_marks[0]["category"] if prop_marks
                   else (cell_marks[0]["category"] if cell_marks else None))
        exact = None
        partial = None
        tie_only = False
        if is_wrong:
            # 「今のままだと何が残るか」= 提案があればその提案、無ければベースのまま。
            comparison_content = (prop_marks[0]["proposal"]["measures"][pid][0]
                                  if prop_marks else base_content)
            mismatch_diff = evtext.diff_cell_content(truth_content, comparison_content)
            tie_only = _is_tie_only_diff(mismatch_diff)
            if prop_marks:
                exact = not mismatch_diff
                partial = event_agreement_ratio(truth_content, comparison_content)
        rows.append({
            "cell": cell_key, "part": pid, "idx": idx,
            "certainty": entry.get("certainty") or "unknown",
            "isWrong": is_wrong, "hasMark": has_mark,
            "hasProposalMark": has_proposal_mark, "category": category,
            "exactMatch": exact, "partialMatch": partial,
            "tieOnlyMismatch": tie_only,
        })
    return rows, marks_doc


def _rate(n, d):
    return (n / float(d)) if d else None


def summarize(rows):
    wrong = [r for r in rows if r["isWrong"]]
    correct = [r for r in rows if not r["isWrong"]]
    marked_wrong = [r for r in wrong if r["hasMark"]]
    exact_known = [r for r in marked_wrong if r["exactMatch"] is not None]
    partial_known = [r for r in marked_wrong if r["partialMatch"] is not None]
    return {
        "cells": len(rows),
        "wrongCells": len(wrong),
        "correctCells": len(correct),
        "detectionRecall": _rate(len([r for r in wrong if r["hasMark"]]), len(wrong)),
        "falseMarkRate": _rate(len([r for r in correct if r["hasMark"]]), len(correct)),
        "markedWrongCells": len(marked_wrong),
        "exactMatchRate": _rate(sum(1 for r in exact_known if r["exactMatch"]),
                                len(exact_known)),
        "partialMatchAvg": (sum(r["partialMatch"] for r in partial_known)
                            / len(partial_known)) if partial_known else None,
        # マークは付いたが提案が無い（structure-suspect/unreadable 等）件数。
        # 検出にはカウントされるが、提案の一致率の分母には入らない。
        "noProposalMarkCount": len([r for r in rows
                                    if r["hasMark"] and not r["hasProposalMark"]]),
        # 誤りセルのうち、提案（または無提案でベースのまま）と正解の差がタイだけの件数。
        "tieOnlyMismatchCount": len([r for r in wrong if r["tieOnlyMismatch"]]),
    }


def breakdown_by(rows, key):
    groups = {}
    for r in rows:
        groups.setdefault(r.get(key) or "unknown", []).append(r)
    return dict((k, summarize(v)) for k, v in sorted(groups.items()))


def call_stats(run_dir, tag, phase=2):
    sub = "phase%d" % int(phase)
    meta = _read_json(os.path.join(run_dir, sub, "ai-runs", tag, "meta.json"), {})
    calls = meta.get("totalCalls") or 0
    return {
        "totalCalls": calls,
        "totalDurationMs": meta.get("totalDurationMs"),
        "totalCostUsd": meta.get("totalCostUsd"),
        "avgDurationMsPerCall": (meta.get("totalDurationMs") / calls) if calls else None,
        "avgCostUsdPerCall": (meta.get("totalCostUsd") / calls) if calls else None,
        "config": meta.get("config"),
        "idxs": meta.get("idxs") or meta.get("systems"),
        "runs": meta.get("runs"),
    }


def build_report(run_dir, tag, truth_path, idx_filter=None, phase=2):
    truth_cells = load_truth(truth_path)
    if int(phase) == 1:
        rows, _marks_doc = evaluate_structure(run_dir, tag, truth_cells, idx_filter=idx_filter)
    else:
        rows, _marks_doc = evaluate(run_dir, tag, truth_cells, idx_filter=idx_filter)
    return {
        "run": run_dir, "tag": tag, "truth": truth_path, "phase": int(phase),
        "summary": summarize(rows),
        "byCategory": breakdown_by(rows, "category"),
        "byPart": breakdown_by(rows, "part"),
        "byCertainty": breakdown_by(rows, "certainty"),
        "calls": call_stats(run_dir, tag, phase=phase),
        "rows": rows,
    }


def _fmt_pct(x):
    return "-" if x is None else "%.1f%%" % (x * 100.0)


def _fmt_num(x, digits=3):
    return "-" if x is None else ("%." + str(digits) + "f") % x


def render_summary_markdown(report):
    """要約（見出し・指標・カテゴリ/パート/certainty 別内訳）。詳細行は含まない。"""
    s = report["summary"]
    lines = []
    lines.append("# AI レビュー採点結果 (tag=%s)" % report["tag"])
    lines.append("")
    lines.append("- 対象セル数: %d（誤り %d / 正しい %d）"
                 % (s["cells"], s["wrongCells"], s["correctCells"]))
    lines.append("- 検出率（誤りセルにマークが付いた割合）: %s" % _fmt_pct(s["detectionRecall"]))
    lines.append("- 誤マーク率（正しいセルにマークが付いた割合）: %s" % _fmt_pct(s["falseMarkRate"]))
    lines.append("- 提案の完全一致率: %s（マークが付いた誤りセル %d 件中）"
                 % (_fmt_pct(s["exactMatchRate"]), s["markedWrongCells"]))
    lines.append("- 提案の部分一致率（イベント単位、平均）: %s" % _fmt_pct(s["partialMatchAvg"]))
    lines.append("- 提案なしマーク（structure-suspect/unreadable 等）の件数: %d"
                 % s["noProposalMarkCount"])
    lines.append("- 不一致のうちタイの差だけが原因の件数: %d 件（誤りセル %d 件中）"
                 % (s["tieOnlyMismatchCount"], s["wrongCells"]))
    c = report["calls"]
    lines.append("- 呼び出し回数: %s / 合計時間: %s ms / 合計コスト: %s USD"
                 % (c["totalCalls"], c["totalDurationMs"], c["totalCostUsd"]))
    lines.append("- 1回あたり: %s ms / %s USD"
                 % (_fmt_num(c["avgDurationMsPerCall"], 0), _fmt_num(c["avgCostUsdPerCall"], 4)))
    if c.get("config"):
        lines.append("- 設定: %r" % (c["config"],))
    lines.append("")

    for title, key in (("カテゴリ別", "byCategory"), ("パート別", "byPart"),
                       ("certainty 別", "byCertainty")):
        lines.append("## %s" % title)
        lines.append("")
        lines.append("| キー | セル数 | 誤り | 検出率 | 誤マーク率 | 完全一致率 | 部分一致(平均) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for k, row in report[key].items():
            lines.append("| %s | %d | %d | %s | %s | %s | %s |" % (
                k, row["cells"], row["wrongCells"], _fmt_pct(row["detectionRecall"]),
                _fmt_pct(row["falseMarkRate"]), _fmt_pct(row["exactMatchRate"]),
                _fmt_pct(row["partialMatchAvg"])))
        lines.append("")
    return "\n".join(lines)


# 後方互換のためのエイリアス（旧名。tests/ドキュメントから参照されることがある）。
render_markdown = render_summary_markdown


def render_rows_markdown(rows):
    """セルごとの 1 行一覧: cell / 正誤 / マーク有無 / カテゴリ / 完全一致 / 部分一致。"""
    lines = ["## セルごとの一覧", "",
            "| cell | 正誤 | マーク | カテゴリ | 完全一致 | 部分一致 | 備考 |",
            "|---|---|---|---|---|---|---|"]
    for r in rows:
        seigo = "誤り" if r["isWrong"] else "正しい"
        mark = ("提案あり" if r["hasProposalMark"] else "提案なし") if r["hasMark"] else "なし"
        category = r["category"] or "-"
        exact = "-" if r["exactMatch"] is None else ("○" if r["exactMatch"] else "×")
        partial = "-" if r["partialMatch"] is None else "%.2f" % r["partialMatch"]
        note = "タイのみ不一致" if r["tieOnlyMismatch"] else ""
        lines.append("| %s | %s | %s | %s | %s | %s | %s |"
                     % (r["cell"], seigo, mark, category, exact, partial, note))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--truth", required=True)
    parser.add_argument("--phase", type=int, default=2, choices=[1, 2],
                        help="1=構造（attributes/midAttributesのみ比較）、2=音符（既定）")
    parser.add_argument("--idx", default=None, help="例: 0-12")
    parser.add_argument("--out", default=None,
                        help="詳細 JSON の出力先（既定 <run>/phase{1,2}/ai-runs/<tag>/eval.json）。"
                             "stdout には出さない")
    args = parser.parse_args(argv)

    idx_filter = None
    if args.idx:
        idx_filter = set(ai_mod.parse_idx_spec(args.idx))

    report = build_report(args.run, args.tag, args.truth, idx_filter=idx_filter, phase=args.phase)

    out_path = args.out or os.path.join(args.run, "phase%d" % args.phase, "ai-runs",
                                        args.tag, "eval.json")
    out_dir = os.path.dirname(out_path)
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")

    sys.stdout.write(render_summary_markdown(report))
    sys.stdout.write("\n")
    sys.stdout.write(render_rows_markdown(report["rows"]))
    sys.stdout.write("\n")
    sys.stderr.write("詳細 JSON: %s\n" % out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
