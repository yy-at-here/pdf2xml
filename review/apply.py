#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/apply.py -- 適用エンジン（承認済みマークをベースに反映する純関数）。

Python 3.8 / stdlib のみ。仕様 §5 と docs/specs/review-data-marks.md。

* :func:`fold_decisions` -- 決定ログ（追記のみ）を畳み込んでマークの現在状態にする。
* :func:`apply`          -- ``apply(base_path, marks, decisions) -> (tree, report)``。
  ベースは書き換えない純関数。書き出しは呼び出し側が
  :func:`review.score.write_tree_atomic` で原子的に行う。
* :func:`freeze`         -- フェーズ 1 の承認を確定して ``phase2/base.musicxml`` を書く。
* :func:`preview_mark`   -- 1 マークの「現状 / 提案後」の standalone XML。

適用の手順（仕様 §5）::

    承認済み抽出 -> baseHash 検証（不一致は適用せず report の stale へ）
    -> 重なるセルを持つ承認済みマークが複数あればエラーとして report
    -> パートごとに idx の大きい方から置換（k≠1 も可）
    -> attributes の正規化 -> 検証

使い方::

    import sys; sys.path.insert(0, '<repo>')
    from review.apply import apply, apply_run, freeze
    tree, report = apply('base.musicxml', marks, decisions)
"""

import io
import json
import os
import xml.etree.ElementTree as ET

from . import convert
from .convert import (
    build_replacement, edit_measure, required_divisions_factor,
    rewrite_leading_attributes, scale_part_divisions,
)
from .excerpt import excerpt
from .score import (
    Score, apply_mid_attributes, canonical_score_xml, initial_state,
    serialize_tree, state_diff_fields, write_tree_atomic,
)

#: review/ パッケージの 1 つ上 = リポジトリルート（古い manifest の source.* はここ基準）
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 決定ログの action -> マークの状態
ACTION_STATE = {
    "approve": "approved",
    "reject": "rejected",
    "manual": "manual",
    "reset": "pending",
}


class ApplyError(Exception):
    pass


# --------------------------------------------------------------------------- 決定ログ

def fold_decisions(decisions):
    """決定ログを畳み込んで ``{mark_id: 'pending'|'approved'|'rejected'|'manual'}``。

    追記のみのログで、マークの現在状態はそのマークの **最後の action**。
    ``reset`` は未決に戻す。未知の action は無視する。
    """
    state = {}
    for row in decisions or []:
        mark = row.get("mark")
        action = row.get("action")
        if mark is None or action not in ACTION_STATE:
            continue
        state[mark] = ACTION_STATE[action]
    return state


def load_decisions(path):
    """decisions.jsonl を読む（空行・壊れた行は飛ばす）。"""
    out = []
    if not os.path.exists(path):
        return out
    with io.open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def load_marks(path):
    """marks.json を読んで marks のリストを返す。"""
    if not os.path.exists(path):
        return []
    with io.open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    if isinstance(doc, list):
        return doc
    return doc.get("marks") or []


# --------------------------------------------------------------------------- 配置

def run_paths(run_dir, phase):
    """レビュー実行ディレクトリの中のパス（仕様 §4.1）。"""
    sub = "phase%d" % int(phase)
    return {
        "manifest": os.path.join(run_dir, "manifest.json"),
        "marks": os.path.join(run_dir, sub, "marks.json"),
        "decisions": os.path.join(run_dir, sub, "decisions.jsonl"),
        "phase2_base": os.path.join(run_dir, "phase2", "base.musicxml"),
        "corrected": os.path.join(run_dir, "corrected.musicxml"),
    }


def load_manifest(run_dir):
    path = os.path.join(run_dir, "manifest.json")
    with io.open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_manifest_path(rel, run_dir):
    """manifest の ``source.*`` のパス文字列を実在するファイルの絶対パスに解決する。

    見つからなければ ``None``。探す順:

    1. 絶対パスならそのまま
    2. 実行ディレクトリ基準（``review_prepare.py`` が今書く形。例 ``../../../output/x.musicxml``）
    3. リポジトリルート基準（旧形式の manifest。例 ``output-run3-p1-4/x.musicxml``）
    4. カレントディレクトリ基準
    5. 実行ディレクトリの祖先（``runs/<book>/<run>/`` の外にリポジトリルートがある旧形式）
    """
    if not rel:
        return None
    if os.path.isabs(rel):
        return rel if os.path.exists(rel) else None
    for root in (run_dir, REPO_ROOT, os.getcwd()):
        cand = os.path.normpath(os.path.join(os.path.abspath(root), rel))
        if os.path.exists(cand):
            return cand
    cur = os.path.abspath(run_dir)
    for _ in range(6):
        cur = os.path.dirname(cur)
        cand = os.path.normpath(os.path.join(cur, rel))
        if os.path.exists(cand):
            return cand
    return None


def resolve_source(manifest, run_dir, key="musicxml"):
    """``manifest['source'][key]``（``musicxml`` / ``omr``）を解決する（:func:`resolve_manifest_path`）。"""
    rel = (manifest.get("source") or {}).get(key)
    if not rel:
        raise ApplyError("manifest に source.%s がありません" % key)
    path = resolve_manifest_path(rel, run_dir)
    if path is None:
        what = "MusicXML" if key == "musicxml" else key
        raise ApplyError("%s が見つかりません: %s" % (what, rel))
    return path


def manifest_part_names(manifest):
    """``manifest['parts']``（``[{'id','name'}, ...]``）を ``{id: name}`` にする。"""
    out = {}
    for row in (manifest or {}).get("parts") or []:
        pid = row.get("id")
        if pid:
            out[pid] = row.get("name") or pid
    return out


def base_path_for(run_dir, phase):
    """そのフェーズのベース XML のパス。"""
    if int(phase) >= 2:
        p = os.path.join(run_dir, "phase2", "base.musicxml")
        if os.path.exists(p):
            return p
    return resolve_source(load_manifest(run_dir), run_dir)


# --------------------------------------------------------------------------- 適用

def _scope(mark):
    sc = mark.get("scope") or {}
    parts = list(sc.get("parts") or [])
    lo = int(sc.get("from", 0))
    hi = int(sc.get("to", lo))
    return parts, lo, hi


def _cells(mark):
    parts, lo, hi = _scope(mark)
    return [(pid, i) for pid in parts for i in range(lo, hi + 1)]


def _desired_from_content(content):
    a = (content or {}).get("attributes") or {}
    return {"divisions": None, "key": a.get("key"), "time": a.get("time"),
            "timeSymbol": a.get("timeSymbol"), "clef": a.get("clef")}


def _inherit(desired, prev):
    out = dict(desired)
    if out.get("time") is None:
        out["time"] = prev.get("time")
        out["timeSymbol"] = prev.get("timeSymbol")
    for f in ("divisions", "key", "clef"):
        if out.get(f) is None:
            out[f] = prev.get(f)
    return out


def _part_children_layout(part_el):
    """``<part>`` の子を「小節の手前にある非小節要素」と小節に分ける（コメント保持）。"""
    prefixes = []
    measures = []
    pending = []
    for child in part_el:
        if child.tag == "measure":
            prefixes.append(pending)
            measures.append(child)
            pending = []
        else:
            pending.append(child)
    return prefixes, measures, pending


def apply(base_path, marks, decisions, color=None):
    """承認済みマークをベースに反映した ``(tree, report)`` を返す（純関数）。

    ``base_path`` は読むだけで書き換えない。``color`` を渡すと、変更・追加した
    ``<note>`` にその色を付ける（UI のプレビュー用）。
    """
    sc = Score.load(base_path)
    report = {
        "base": base_path,
        "applied": [],
        "stale": [],
        "conflicts": [],
        "skipped": [],
        "errors": [],
        "warnings": [],
        "changes": {},
        "divisionsScaled": {},
        "fillStatus": {},
        "measureCounts": {},
    }
    states = fold_decisions(decisions)
    approved = [m for m in (marks or []) if states.get(m.get("id")) == "approved"]

    # 1. baseHash の検証
    fresh = []
    for mark in approved:
        bad = []
        for key, want in (mark.get("baseHash") or {}).items():
            pid, _, i = key.partition(":")
            try:
                actual = sc.cell_hash(pid, int(i))
            except (KeyError, IndexError, ValueError):
                actual = None
            if actual != want:
                bad.append({"cell": key, "expected": want, "actual": actual})
        if bad:
            report["stale"].append({"mark": mark.get("id"), "cells": bad})
        else:
            fresh.append(mark)

    # 2. 重なり
    owners = {}
    for mark in fresh:
        for pid, i in _cells(mark):
            owners.setdefault("%s:%d" % (pid, i), []).append(mark.get("id"))
    conflicted = set()
    for cell in sorted(owners):
        ids = owners[cell]
        if len(ids) > 1:
            report["conflicts"].append({"cell": cell, "marks": ids})
            conflicted.update(ids)
    if report["conflicts"]:
        report["errors"].append(
            "同じセルに掛かる承認が %d 件あります（どれも適用しません）"
            % len(report["conflicts"]))

    applicable = []
    for mark in fresh:
        if mark.get("id") in conflicted:
            continue
        if not (mark.get("proposal") or {}).get("measures"):
            report["skipped"].append({"mark": mark.get("id"), "reason": "no-proposal"})
            continue
        applicable.append(mark)

    # 3. divisions の倍率（提案の音価が現在の divisions で整数にならない場合）
    for pid in sc.part_ids:
        factor = 1
        for mark in applicable:
            contents = (mark["proposal"]["measures"] or {}).get(pid)
            if not contents:
                continue
            _, lo, _hi = _scope(mark)
            try:
                divisions = sc.state_at0(pid, lo)["divisions"] or 1
            except IndexError:
                continue
            need = required_divisions_factor(contents, divisions)
            factor = factor * need // _gcd(factor, need)
        if factor != 1:
            scale_part_divisions(sc.part_element(pid), factor)
            report["divisionsScaled"][pid] = factor
    if report["divisionsScaled"]:
        sc.invalidate()

    # 4. パートごとに idx の大きい方から置換
    entries_by_part = {}
    for pid in sc.part_ids:
        prefixes, measures, trailing = _part_children_layout(sc.part_element(pid))
        entries = []
        for i, m in enumerate(measures):
            entries.append({
                "el": m, "prefix": prefixes[i], "replaced": False,
                "desired": None, "mid": sc.mid_attributes(pid, i),
                "base_before": sc.state_before(pid, i),
                "base_at0": sc.state_at0(pid, i),
                "mark": None,
            })
        part_marks = [m for m in applicable
                      if (m["proposal"]["measures"] or {}).get(pid)]
        part_marks.sort(key=lambda m: _scope(m)[1], reverse=True)
        for mark in part_marks:
            _, lo, hi = _scope(mark)
            contents = mark["proposal"]["measures"][pid]
            if lo < 0 or hi >= len(measures) or hi < lo:
                report["errors"].append(
                    "%s: %s の idx %d-%d はベースの範囲外です"
                    % (mark.get("id"), pid, lo, hi))
                continue
            divisions = sc.state_at0(pid, lo)["divisions"] or 1
            old_measures = [entries[t]["el"] for t in range(lo, hi + 1)]
            try:
                if len(contents) == 1 and lo == hi:
                    new_el, changes = edit_measure(
                        old_measures[0], contents[0], divisions)
                    new_els = [new_el]
                else:
                    new_els, changes = build_replacement(
                        old_measures, contents, divisions)
            except Exception as exc:                       # noqa: BLE001
                report["errors"].append(
                    "%s: %s idx %d-%d の置換に失敗: %s"
                    % (mark.get("id"), pid, lo, hi, exc))
                continue
            if color:
                convert.colorize(changes, color)
            new_entries = []
            for j, el in enumerate(new_els):
                new_entries.append({
                    "el": el,
                    "prefix": entries[lo]["prefix"] if j == 0 else [],
                    "replaced": True,
                    "desired": _desired_from_content(contents[j]),
                    "mid": (contents[j].get("midAttributes") or []),
                    "base_before": None, "base_at0": None,
                    "mark": mark.get("id"),
                })
            entries[lo:hi + 1] = new_entries
            report["changes"].setdefault(mark.get("id"), []).extend(
                {"part": pid, "kind": c["kind"], "voice": c.get("voice"),
                 "onset": c.get("onset"), "pitches": c.get("pitches"),
                 "notes": len(c.get("notes") or [])}
                for c in changes)
            if mark.get("id") not in report["applied"]:
                report["applied"].append(mark.get("id"))
        entries_by_part[pid] = (entries, trailing)

    # 5. attributes の正規化
    for pid in sc.part_ids:
        entries, _ = entries_by_part[pid]
        normalize_attributes(entries)

    # 6. 木に書き戻す
    for pid in sc.part_ids:
        entries, trailing = entries_by_part[pid]
        part_el = sc.part_element(pid)
        children = []
        for e in entries:
            children.extend(e["prefix"])
            children.append(e["el"])
        children.extend(trailing)
        part_el[:] = children
    sc.invalidate()

    # 7. 検証
    _validate(sc, report, applicable)
    tree = sc.tree
    tree.review_header = sc.header
    tree.review_tail = sc.tail
    return tree, report


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def normalize_attributes(entries):
    """パートを先頭から歩き、直前の終了状態と違うフィールドだけ ``<attributes>`` に出す。

    未変更セルで、直前の終了状態も望ましい開始状態もベースと同じなら **触らない**
    （承認ゼロのとき出力がベースとバイト一致するのはこの規則のおかげ）。
    """
    prev = initial_state()
    for e in entries:
        if e["replaced"]:
            desired = _inherit(e["desired"], prev)
        else:
            desired = dict(e["base_at0"])
        untouched = (
            not e["replaced"]
            and prev == e["base_before"]
            and desired == e["base_at0"]
        )
        if not untouched:
            fields = state_diff_fields(prev, desired)
            rewrite_leading_attributes(e["el"], desired, fields)
        prev = apply_mid_attributes(desired, e["mid"])
    return entries


def _validate(sc, report, applicable):
    counts = {}
    for pid in sc.part_ids:
        counts[pid] = sc.measure_count(pid)
    report["measureCounts"] = counts
    if len(set(counts.values())) > 1:
        report["warnings"].append("パートごとに小節数が違います: %r" % (counts,))

    tally = {}
    for pid in sc.part_ids:
        for i in range(sc.measure_count(pid)):
            st = sc.fill_status(pid, i)["status"]
            tally[st] = tally.get(st, 0) + 1
    report["fillStatus"] = tally

    touched = set()
    for mark in applicable:
        if mark.get("id") not in report["applied"]:
            continue
        parts, lo, hi = _scope(mark)
        contents = mark["proposal"]["measures"] or {}
        for pid in parts:
            k = len(contents.get(pid) or [])
            for j in range(max(k, 1)):
                touched.add((mark.get("id"), pid, lo + j))
    for mark_id, pid, i in sorted(touched, key=lambda t: (t[1], t[2])):
        if i >= sc.measure_count(pid):
            continue
        m = sc.measure(pid, i)
        fill = sc.fill_status(pid, i)
        if fill["status"] not in ("OK",) and m.get("implicit") != "yes":
            report["warnings"].append(
                "%s: %s idx %d は %s（expected=%s actual=%s）"
                % (mark_id, pid, i, fill["status"], fill["expected"], fill["actual"]))

    try:
        ET.fromstring(serialize_tree(sc.tree).encode("utf-8"))
    except ET.ParseError as exc:
        report["errors"].append("整形式でない XML になりました: %s" % (exc,))


# --------------------------------------------------------------------------- 実行

def apply_run(run_dir, phase, write=True, color=None):
    """実行ディレクトリのフェーズ N を適用して ``corrected.musicxml`` を書く。"""
    paths = run_paths(run_dir, phase)
    base = base_path_for(run_dir, phase)
    marks = load_marks(paths["marks"])
    decisions = load_decisions(paths["decisions"])
    tree, report = apply(base, marks, decisions, color=color)
    report["phase"] = int(phase)
    if write:
        write_tree_atomic(paths["corrected"], tree)
        report["output"] = paths["corrected"]
    return tree, report


def renumber_measures(root):
    """小節番号を振り直す（弱起 implicit = 0、以降 1 からの連番。全パート共通）。"""
    for part in root.findall("part"):
        number = None
        for i, m in enumerate(part.findall("measure")):
            if i == 0:
                number = 0 if m.get("implicit") == "yes" else 1
            else:
                number += 1
            m.set("number", str(number))
    return root


def freeze(run_dir, write=True):
    """フェーズ 1 の承認を適用し、小節番号を振り直して phase2/base.musicxml を書く。"""
    tree, report = apply_run(run_dir, 1, write=write)
    renumber_measures(tree.getroot())
    out = os.path.join(run_dir, "phase2", "base.musicxml")
    if write:
        if not os.path.isdir(os.path.dirname(out)):
            os.makedirs(os.path.dirname(out))
        write_tree_atomic(out, tree)
        report["frozen"] = out
    report["renumbered"] = True
    return tree, report


# --------------------------------------------------------------------------- プレビュー

def preview_mark(base_path, mark, clean=True, part_names=None,
                 color=convert.CHANGE_COLOR):
    """1 マークの ``{'before': xml, 'after': xml, 'changes': ..., 'report': ...}``
    （standalone・after は変更音符に色）。

    提案の無いマーク（``proposal: null``。機械チェックのみ・``structure-suspect``）
    は ``apply`` に掛けない（内容が変わらないので「提案後」を見せる意味が無い）。
    その場合は落ちずに ``after: None``・``changes: []`` を返す（CLI 実装者から
    報告のあった不具合、M3 §8.3）。
    """
    parts, lo, hi = _scope(mark)
    if not parts:
        raise ApplyError("mark に scope.parts がありません")
    base = Score.load(base_path)
    before = excerpt(base, parts, lo, hi, clean=clean, part_names=part_names)

    if not (mark.get("proposal") or {}).get("measures"):
        empty_report = {
            "base": base_path, "applied": [], "stale": [], "conflicts": [],
            "skipped": [{"mark": mark.get("id"), "reason": "no-proposal"}],
            "errors": [], "warnings": [], "changes": {}, "divisionsScaled": {},
            "fillStatus": {}, "measureCounts": {},
        }
        return {"before": before, "after": None, "changes": [], "report": empty_report}

    fake = dict(mark)
    fake["id"] = mark.get("id") or "__preview__"
    decisions = [{"mark": fake["id"], "action": "approve"}]
    tree, report = apply(base_path, [fake], decisions, color=color)
    after_sc = Score.from_tree(tree)
    contents = (fake.get("proposal") or {}).get("measures") or {}
    k = max([len(v) for v in contents.values()] or [hi - lo + 1])
    after = excerpt(after_sc, parts, lo, lo + max(k, 1) - 1, clean=clean,
                    part_names=part_names)
    changes = (report.get("changes") or {}).get(fake["id"]) or []
    return {"before": before, "after": after, "changes": changes, "report": report}


# --------------------------------------------------------------------------- 比較

def same_normalized(path_or_tree_a, path_or_tree_b):
    """2 つのスコアが「正規化一致」かどうか（テスト・検収用）。"""
    def _root(x):
        if isinstance(x, str):
            return Score.load(x).root
        if hasattr(x, "getroot"):
            return x.getroot()
        if isinstance(x, Score):
            return x.root
        return x
    return canonical_score_xml(_root(path_or_tree_a)) == \
        canonical_score_xml(_root(path_or_tree_b))
