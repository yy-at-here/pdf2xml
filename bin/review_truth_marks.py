#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_truth_marks.py -- 正解データ（truth/page-N.json）からフェーズ1（構造）の
マークを作る。M1 の精度計測用に、AI を使わず「正解どおりの構造修正」を機械的に
用意するためのツール。docs/specs/review-tool.md / review-data-marks.md。

Python 3.8 / stdlib のみ。

正解データ（``{"cells": {"P3:7": CellContent + {"certainty": ...}}}``）の
``attributes``/``midAttributes`` が現状の ``--xml`` のセルと違うセルについて、
**提案 = 現状の CellContent の attributes/midAttributes だけを正解の値に差し替えた
もの（voices は現状のまま）** のフェーズ1マークを作る。voices の違いはフェーズ2の
対象なのでここでは見ない。

``--repitch`` を付けると、音部記号・調号が変わるセルの提案を
:func:`review.repitch.reclef_cell` の結果にする（各音符の**五線上の位置を保ったまま**
音名を計算し直す）。``source`` は ``"truth"`` のまま、``reason`` に一文が足され、
``evidence.repitch`` が ``true`` になる。既定はオフで、付けなければ挙動は変わらない。

同じ idx で全パートが「拍子（time/timeSymbol）だけ」同じ値に変わる場合は、
1件のスタックマーク（scope.parts = 全パート）にまとめる。それ以外はパートごとの
マークになる（1パートで clef と key など複数フィールドが変わっていれば、
そのパートの1マークにまとめて入れる）。

Usage::

    python3 bin/review_truth_marks.py \\
        --xml output-run3-p1-4/korngold_quartet.musicxml \\
        --truth runs/korngold_quartet/p1-4/truth/page-1.json \\
        --out runs/korngold_quartet/p1-eval/phase1/marks.json \\
        [--idx 0-12] [--repitch]

marks.json は ``{"version":1,"phase":"structure","marks":[...]}``（review/checks.py /
review/apply.py と同じ包み）。各マークの ``source`` は ``"truth"``、``category`` は
``time-signature`` / ``key-signature`` / ``clef``。
"""

import argparse
import copy
import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)  # the review/ package lives at the repo root

from review.repitch import reclef_cell  # noqa: E402
from review.score import Score  # noqa: E402

CATEGORY_FOR_FIELD = {"time": "time-signature", "key": "key-signature", "clef": "clef"}
#: ``--repitch`` で提案を付け替えたときに reason に足す一文
REPITCH_NOTE = "音高を五線位置を保って付け替え"
#: 複数フィールドが同時に変わったときにカテゴリを1つに決めるための優先順位
#: （review-tool.md §4.2 の語彙順: time-signature | key-signature | clef | ...）。
CATEGORY_PRIORITY = ["time-signature", "key-signature", "clef"]


def parse_idx_spec(text):
    """``"5-8,12"`` -> ``{5,6,7,8,12}``。"""
    out = set()
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        if "-" in piece:
            lo, _, hi = piece.partition("-")
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(piece))
    return out


def _norm_mid(mid):
    """比較用に midAttributes を正規化する（``index`` は位置のヒントであって内容では
    ないので無視する。§2.2 のとおり onset だけで比較できる）。"""
    out = []
    for m in mid or []:
        out.append(tuple(sorted((k, v) for k, v in m.items() if k != "index")))
    return out


def _attr_diff_fields(current_attrs, truth_attrs):
    """``current_attrs`` と ``truth_attrs`` が違うフィールド名のリスト（順序固定）。"""
    fields = []
    if (current_attrs.get("time"), current_attrs.get("timeSymbol")) != \
            (truth_attrs.get("time"), truth_attrs.get("timeSymbol")):
        fields.append("time")
    if current_attrs.get("key") != truth_attrs.get("key"):
        fields.append("key")
    if current_attrs.get("clef") != truth_attrs.get("clef"):
        fields.append("clef")
    return fields


def _category(fields, mid_changed):
    cats = set(CATEGORY_FOR_FIELD[f] for f in fields)
    if mid_changed:
        cats.add("clef")
    for c in CATEGORY_PRIORITY:
        if c in cats:
            return c
    return "other"


def _fmt_time(attrs):
    t = attrs.get("time")
    sym = attrs.get("timeSymbol")
    return "%s%s" % (t, "(%s)" % sym if sym else "")


def _fmt_mid(mid):
    if not mid:
        return "なし"
    return ", ".join("onset=%s:%s" % (m.get("onset"), m.get("clef")) for m in mid)


def _describe_change(current_attrs, current_mid, truth_attrs, truth_mid,
                     fields, mid_changed):
    msgs = []
    if "time" in fields:
        msgs.append("拍子を %s から %s に修正"
                    % (_fmt_time(current_attrs), _fmt_time(truth_attrs)))
    if "key" in fields:
        msgs.append("調号(fifths)を %s から %s に修正"
                    % (current_attrs.get("key"), truth_attrs.get("key")))
    if "clef" in fields:
        msgs.append("小節頭の音部記号を %s から %s に修正"
                    % (current_attrs.get("clef"), truth_attrs.get("clef")))
    if mid_changed:
        msgs.append("小節途中の音部記号変更を [%s] から [%s] に修正"
                    % (_fmt_mid(current_mid), _fmt_mid(truth_mid)))
    return "; ".join(msgs)


def _proposal_content(current_content, truth_attrs, truth_mid):
    """提案 CellContent: attributes/midAttributes を正解に差し替え、voices は現状のまま。"""
    content = copy.deepcopy(current_content)
    content["attributes"] = {
        "time": truth_attrs.get("time"),
        "timeSymbol": truth_attrs.get("timeSymbol"),
        "key": truth_attrs.get("key"),
        "clef": truth_attrs.get("clef"),
    }
    content["midAttributes"] = copy.deepcopy(truth_mid or [])
    return content


def _build_proposal(score, part_id, idx, diff, repitch):
    """提案 CellContent を作る。``(content, repitched, warnings)``。

    ``repitch`` が真で、そのセルに音部記号・調号（小節途中のものを含む）の差が
    あれば :func:`review.repitch.reclef_cell` を通す。実際に音高が変わったときだけ
    ``repitched`` が真になる（拍子だけの差や、小節末の音部記号のように鳴る音に
    影響しない差では、提案は ``--repitch`` なしと同じものになる）。
    """
    wants = "clef" in diff["fields"] or "key" in diff["fields"] or diff["midChanged"]
    if repitch and wants:
        out = reclef_cell(score, part_id, idx, diff["truthAttrs"], diff["truthMid"])
        changed_voices = out["content"]["voices"] != diff["current"]["voices"]
        return out["content"], changed_voices, list(out["warnings"])
    return _proposal_content(diff["current"], diff["truthAttrs"], diff["truthMid"]), \
        False, []


class _IdAllocator(object):
    def __init__(self):
        self._n = {}

    def next(self, idx, token):
        key = (idx, token)
        n = self._n.get(key, 0) + 1
        self._n[key] = n
        return "p1-%04d-%s-t%d" % (idx, token, n)


def build_truth_marks(score, truth_doc, idx_filter=None, repitch=False):
    """正解データと ``score`` の差から、フェーズ1マークのリストを作る（idx, id 順）。

    ``repitch=True`` なら、音部記号・調号が変わるセルの提案を
    :func:`review.repitch.reclef_cell`（五線位置を保った音高の付け替え）の結果にする。
    """
    cells = truth_doc.get("cells") or {}
    lo, hi = truth_doc.get("idxRange") or [0, -1]
    if idx_filter is not None:
        idxs = sorted(idx_filter)
    else:
        idxs = list(range(lo, hi + 1))

    ids = _IdAllocator()
    marks = []

    for idx in idxs:
        present_parts = []
        diffs = {}
        for pid in score.part_ids:
            key = "%s:%d" % (pid, idx)
            truth_cell = cells.get(key)
            if truth_cell is None or idx >= score.measure_count(pid):
                continue
            present_parts.append(pid)
            current = score.cell_content(pid, idx)
            truth_attrs = truth_cell.get("attributes") or {}
            truth_mid = truth_cell.get("midAttributes") or []
            fields = _attr_diff_fields(current["attributes"], truth_attrs)
            mid_changed = _norm_mid(current["midAttributes"]) != _norm_mid(truth_mid)
            if not fields and not mid_changed:
                continue
            diffs[pid] = {
                "fields": fields, "midChanged": mid_changed,
                "current": current, "truthAttrs": truth_attrs, "truthMid": truth_mid,
            }
        if not diffs:
            continue

        stackable = (
            len(present_parts) > 1
            and set(diffs) == set(present_parts)
            and all(d["fields"] == ["time"] and not d["midChanged"]
                    for d in diffs.values())
            and len(set((d["truthAttrs"].get("time"), d["truthAttrs"].get("timeSymbol"))
                        for d in diffs.values())) == 1
        )

        if stackable:
            parts = [pid for pid in score.part_ids if pid in diffs]
            proposal_measures = {}
            base_hash = {}
            for pid in parts:
                d = diffs[pid]
                proposal_measures[pid] = [_proposal_content(
                    d["current"], d["truthAttrs"], d["truthMid"])]
                base_hash["%s:%d" % (pid, idx)] = score.cell_hash(pid, idx)
            d0 = diffs[parts[0]]
            reason = _describe_change(d0["current"]["attributes"], [],
                                      d0["truthAttrs"], [], ["time"], False)
            marks.append({
                "id": ids.next(idx, "ALL"),
                "phase": "structure",
                "scope": {"parts": parts, "from": idx, "to": idx},
                "baseHash": base_hash,
                "source": "truth",
                "category": "time-signature",
                "confidence": 1.0,
                "reason": reason,
                "evidence": {},
                "proposal": {"measures": proposal_measures},
                "supersedes": None,
            })
            continue

        for pid in [p for p in score.part_ids if p in diffs]:
            d = diffs[pid]
            content, repitched, warns = _build_proposal(score, pid, idx, d, repitch)
            category = _category(d["fields"], d["midChanged"])
            reason = _describe_change(
                d["current"]["attributes"], d["current"]["midAttributes"],
                d["truthAttrs"], d["truthMid"], d["fields"], d["midChanged"])
            evidence = {}
            if repitched:
                reason = "%s; %s" % (reason, REPITCH_NOTE)
                evidence["repitch"] = True
                if warns:
                    evidence["repitchWarnings"] = warns
            marks.append({
                "id": ids.next(idx, pid),
                "phase": "structure",
                "scope": {"parts": [pid], "from": idx, "to": idx},
                "baseHash": {"%s:%d" % (pid, idx): score.cell_hash(pid, idx)},
                "source": "truth",
                "category": category,
                "confidence": 1.0,
                "reason": reason,
                "evidence": evidence,
                "proposal": {"measures": {pid: [content]}},
                "supersedes": None,
            })

    marks.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    return marks


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xml", required=True, help="現状のベース MusicXML")
    ap.add_argument("--truth", required=True, help="truth/page-N.json")
    ap.add_argument("--out", required=True, help="出力先 marks.json")
    ap.add_argument("--idx", default=None,
                    help="対象 idx（例 0-12）。省略時は truth の idxRange 全体")
    ap.add_argument("--repitch", action="store_true",
                    help="音部記号・調号が変わるセルの提案で、五線位置を保ったまま"
                         "音高を付け替える（既定オフ）")
    args = ap.parse_args(argv)

    with open(args.truth, "r", encoding="utf-8") as f:
        truth_doc = json.load(f)
    score = Score.load(args.xml)

    idx_filter = parse_idx_spec(args.idx) if args.idx else None
    marks = build_truth_marks(score, truth_doc, idx_filter=idx_filter,
                              repitch=args.repitch)

    doc = {"version": 1, "phase": "structure", "marks": marks}
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, args.out)

    by_cat = {}
    for m in marks:
        by_cat[m["category"]] = by_cat.get(m["category"], 0) + 1
    repitched = sum(1 for m in marks if (m.get("evidence") or {}).get("repitch"))
    sys.stderr.write("wrote %d mark(s) %s to %s\n" % (len(marks), by_cat, args.out))
    if args.repitch:
        sys.stderr.write("repitched %d mark(s)\n" % repitched)
    return 0


if __name__ == "__main__":
    sys.exit(main())
