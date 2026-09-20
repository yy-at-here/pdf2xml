#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/checks.py -- machine (rule-based) checks -> source:"rule" marks (review-tool.md §6).

Python 3.8 / stdlib only. Needs ``review.score.Score`` (for per-cell fill status / content /
hash) and a ``review.mapping.MappingResult`` (for the OMR-side stack/abnormal info and
mappingWarnings).

marks.json is ``{"version": 1, "phase": "structure"|"notes", "marks": [...]}``, each mark
shaped per review-tool.md §4.2, sorted by ``(scope.from, id)`` for stable diffs -- this is
bin/review/apply.py's own convention (see tests/review/fixtures/marks-phase1.json), not
something invented here. ``load_marks``/``write_rule_marks`` implement the merge rule from
review-tool.md's task brief: replace every ``source == "rule"`` mark with the freshly
computed ones, leave every other mark (``ai`` / ``ai+rule`` / ``hint``) untouched.

Two phases:

- **phase 1 (structure)**, ``phase1_checks(score, mapping_result)``:
  - r1: a stack where a **majority** of parts are UNDERFULL/OVERFULL by the *same* amount
    -> ``time-signature`` suspicion, scope = all parts. (Deliberately "majority", not
    "all": review-tool.md's own p1-4 idx 7 has 3 of 4 parts short by exactly 1 quarter note
    and the 4th part (P3) happens to be OK for that bar -- an "all parts" rule would miss
    it entirely, so this checks for the most common non-zero diff value across parts and
    fires when it covers more than half of them.) **Skipped for an idx that is
    ``implicit`` (pickup/anacrusis measure) for any part** -- being short of a full bar is
    normal there, not a time-signature symptom.
  - r2: the parts don't even agree on which time signature is in effect at this idx.
    Compares only ``beats``/``beat-type`` (``cell_content()['attributes']['time']``,
    e.g. ``"4/4"``); the printed **symbol** (``timeSymbol``: common-time C vs a plain
    ``4/4``) is engraving style, not a different meter, so it is ignored here.
  - r3: parts disagree on total measure count -> ``measure-extra``.
  - r4: a mapping warning of kind ``count-mismatch`` at (sheet, system) granularity ->
    ``measure-split`` (XML has fewer measures than the OMR stacks: probably a missed
    barline) or ``measure-merge`` (XML has more: probably a phantom/duplicated measure).
- **phase 2 (notes)**, ``phase2_checks(score, mapping_result, explained_idxs)``:
  - UNDERFULL/OVERFULL cells whose idx isn't already covered by a phase-1 mark -> ``duration``.
    **UNDERFULL is skipped when that (part, idx) cell is ``implicit``** (a pickup measure is
    expected to be short); OVERFULL is still flagged even when implicit (a pickup measure
    should never have *more* than its printed partial duration).
  - cells where the ``.omr`` marked that part's measure ``abnormal="true"`` -> ``structure-suspect``.

Usage (library only -- no CLI; called from bin/review_prepare.py / bin/review_check.py)::

    from review.checks import phase1_checks, phase2_checks, explained_idxs, \\
        load_marks, write_rule_marks
"""

import json
import os
from fractions import Fraction


# --------------------------------------------------------------------------- mark building

class MarkIdAllocator(object):
    """``p{phase}-{idx:04d}-{part|ALL}-r{n}`` with n counting per (phase, idx, part-token)."""

    def __init__(self):
        self._counters = {}

    def next(self, phase, idx, part_token):
        key = (phase, idx, part_token)
        n = self._counters.get(key, 0) + 1
        self._counters[key] = n
        return "p%d-%04d-%s-r%d" % (phase, idx, part_token, n)


def _base_hash(score, parts, idx_from, idx_to):
    out = {}
    for pid in parts:
        for idx in range(idx_from, idx_to + 1):
            if idx < score.measure_count(pid):
                out["%s:%d" % (pid, idx)] = score.cell_hash(pid, idx)
    return out


def make_mark(mark_id, phase, scope_parts, idx_from, idx_to, base_hash, category,
              confidence, reason):
    return {
        "id": mark_id,
        "phase": phase,  # "structure" | "notes"
        "scope": {"parts": list(scope_parts), "from": idx_from, "to": idx_to},
        "baseHash": base_hash,
        "source": "rule",
        "category": category,
        "confidence": confidence,
        "reason": reason,
        "evidence": {},
        "proposal": None,
        "supersedes": None,
    }


def _fmt_frac(fr):
    fr = Fraction(fr)
    if fr.denominator == 1:
        return str(fr.numerator)
    return "%d/%d" % (fr.numerator, fr.denominator)


def _is_implicit(score, pid, idx):
    """True if part ``pid``'s measure at ``idx`` is a pickup/anacrusis (implicit="yes")."""
    return score.measure(pid, idx).get("implicit") == "yes"


def _diff(status):
    """{'status','expected','actual'} -> signed Fraction(actual-expected), or None if OK/unknown."""
    if status["status"] not in ("UNDERFULL", "OVERFULL"):
        return None
    if status["expected"] is None or status["actual"] is None:
        return None
    try:
        return Fraction(status["actual"]) - Fraction(status["expected"])
    except (ValueError, ZeroDivisionError):
        return None


# --------------------------------------------------------------------------- phase 1

def phase1_checks(score, mapping_result):
    """Structural rule checks (r1-r4). Returns a list of mark dicts, idx order."""
    marks = []
    ids = MarkIdAllocator()
    part_ids = mapping_result.part_ids
    n_parts = len(part_ids)
    idxs = sorted(ms.idx for ms in mapping_result.stacks)

    for idx in idxs:
        statuses = {}
        for pid in part_ids:
            if idx < score.measure_count(pid):
                statuses[pid] = score.fill_status(pid, idx)

        idx_is_implicit = any(_is_implicit(score, pid, idx) for pid in statuses)

        # r1: majority of parts share the same non-zero diff -> time-signature suspicion.
        # A pickup/anacrusis measure is *supposed* to be short of a full bar in every part,
        # so it is excluded entirely (not just de-prioritised) rather than flagged.
        if not idx_is_implicit:
            diffs = {pid: _diff(st) for pid, st in statuses.items()}
            nonzero = {pid: d for pid, d in diffs.items() if d is not None and d != 0}
            if nonzero:
                groups = {}
                for pid, d in nonzero.items():
                    groups.setdefault(d, []).append(pid)
                best_diff, best_parts = max(groups.items(), key=lambda kv: len(kv[1]))
                if len(best_parts) * 2 > n_parts:
                    base_hash = _base_hash(score, part_ids, idx, idx)
                    detail = " / ".join(
                        "%s: 期待%s 実際%s(%s)" % (pid, statuses[pid]["expected"],
                                                 statuses[pid]["actual"], statuses[pid]["status"])
                        for pid in part_ids if pid in statuses)
                    sign = "不足" if best_diff < 0 else "超過"
                    reason = ("%d/%dパートが同じ量(%s拍)だけ%s。拍子の誤読の疑い。 %s"
                              % (len(best_parts), n_parts, _fmt_frac(abs(best_diff)), sign,
                                 detail))
                    confidence = 0.65 if len(best_parts) == n_parts else 0.45
                    mid = ids.next(1, idx, "ALL")
                    marks.append(make_mark(mid, "structure", part_ids, idx, idx, base_hash,
                                            "time-signature", confidence, reason))

        # r2: parts disagree on the effective time signature (beats/beat-type) at this idx.
        # The printed symbol (common-time C vs a plain "4/4") is engraving style, not a
        # different meter, so grouping is by "time" alone -- timeSymbol is not part of the key.
        times = {}
        for pid in statuses:
            content = score.cell_content(pid, idx)
            t = content["attributes"].get("time")
            times.setdefault(t, []).append(pid)
        if len(times) > 1:
            base_hash = _base_hash(score, part_ids, idx, idx)
            detail = " / ".join(
                "%s: %s" % (",".join(ps), t or "?")
                for t, ps in sorted(times.items(), key=lambda kv: kv[1]))
            reason = "パート間で有効な拍子記号(拍数/拍の単位)が食い違っている。%s" % detail
            mid = ids.next(1, idx, "ALL")
            marks.append(make_mark(mid, "structure", part_ids, idx, idx, base_hash,
                                    "time-signature", 0.7, reason))

    # r3: parts disagree on total measure count.
    counts = {pid: score.measure_count(pid) for pid in part_ids}
    if len(set(counts.values())) > 1:
        anchor = max(0, min(counts.values()) - 1)
        base_hash = _base_hash(score, part_ids, anchor, anchor)
        detail = ", ".join("%s:%d小節" % (pid, counts[pid]) for pid in part_ids)
        reason = "パート間で総小節数が異なる（%s）。どこかで小節の分割/結合/欠落がある疑い。" % detail
        mid = ids.next(1, anchor, "ALL")
        marks.append(make_mark(mid, "structure", part_ids, anchor, anchor, base_hash,
                                "measure-extra", 0.5, reason))

    # r4: mappingWarnings of kind count-mismatch -> measure-split/measure-merge suspicion.
    by_sheet_system = {}
    for ms in mapping_result.stacks:
        by_sheet_system.setdefault((ms.sheet, ms.system), []).append(ms.idx)
    for w in mapping_result.warnings:
        if w.kind != "count-mismatch" or w.system is None:
            continue
        idx_list = by_sheet_system.get((w.sheet, w.system))
        if not idx_list:
            continue
        idx_from, idx_to = min(idx_list), max(idx_list)
        base_hash = _base_hash(score, part_ids, idx_from, idx_to)
        if w.omr_count is not None and w.xml_count is not None and w.omr_count > w.xml_count:
            category = "measure-merge"  # fewer XML measures than OMR stacks
        else:
            category = "measure-split"  # more XML measures than OMR stacks (or unknown)
        reason = "sheet %s system %s の対応付けで小節数が一致しない: %s" % (w.sheet, w.system, w.detail)
        mid = ids.next(1, idx_from, "ALL")
        marks.append(make_mark(mid, "structure", part_ids, idx_from, idx_to, base_hash,
                                category, 0.4, reason))

    marks.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    return marks


def explained_idxs(phase1_marks):
    """idx set already covered by a phase-1 mark (phase 2 skips duration marks there).

    Takes marks of any source (rule/ai/ai+rule/hint) -- by the time phase 2 runs, a
    structural issue phase 1 flagged may have come from the AI reviewer rather than a rule,
    and it should still suppress the redundant note-level duration mark at that idx.
    """
    out = set()
    for m in phase1_marks:
        for i in range(m["scope"]["from"], m["scope"]["to"] + 1):
            out.add(i)
    return out


# --------------------------------------------------------------------------- phase 2

def phase2_checks(score, mapping_result, explained=None):
    """Notes-phase rule checks. ``explained``: idx set from :func:`explained_idxs` to skip
    (already flagged structurally in phase 1) for the UNDERFULL/OVERFULL check."""
    explained = explained or set()
    marks = []
    ids = MarkIdAllocator()
    part_ids = mapping_result.part_ids

    for idx in sorted(ms.idx for ms in mapping_result.stacks):
        if idx in explained:
            continue
        for pid in part_ids:
            if idx >= score.measure_count(pid):
                continue
            st = score.fill_status(pid, idx)
            if st["status"] in ("UNDERFULL", "OVERFULL"):
                if st["status"] == "UNDERFULL" and _is_implicit(score, pid, idx):
                    continue  # a pickup measure is expected to be short; OVERFULL still flags
                base_hash = {"%s:%d" % (pid, idx): score.cell_hash(pid, idx)}
                reason = ("期待拍数 %s に対し実際 %s（%s）。音符の過不足の疑い。"
                          % (st["expected"], st["actual"], st["status"]))
                mid = ids.next(2, idx, pid)
                marks.append(make_mark(mid, "notes", [pid], idx, idx, base_hash,
                                        "duration", 0.5, reason))

    for ms in mapping_result.stacks:
        for pid in ms.abnormal_parts:
            if pid not in part_ids or ms.idx >= score.measure_count(pid):
                continue
            base_hash = {"%s:%d" % (pid, ms.idx): score.cell_hash(pid, ms.idx)}
            reason = ("Audiverisがこの小節（.omrスタックid=%s）をabnormalと判定している。"
                       "認識の信頼度が低い疑い。" % ms.stack_id)
            mid = ids.next(2, ms.idx, pid)
            marks.append(make_mark(mid, "notes", [pid], ms.idx, ms.idx, base_hash,
                                    "structure-suspect", 0.4, reason))

    marks.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    return marks


# --------------------------------------------------------------------------- marks.json I/O

def load_marks(path):
    """Read marks.json's ``marks`` list. Accepts either shape: ``{"version":..,"phase":..,
    "marks":[...]}`` (bin/review/apply.py's own fixtures, e.g. tests/review/fixtures/
    marks-phase1.json -- the convention used everywhere else in this tool) or a bare
    ``[...]`` list (also accepted by apply.py's own ``load_marks``)."""
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else data.get("marks", [])


def write_rule_marks(path, new_rule_marks, phase_name):
    """Replace every ``source == "rule"`` mark in ``path`` with ``new_rule_marks``; every
    other mark (ai / ai+rule / hint) is kept as-is. ``phase_name`` is ``"structure"`` (phase
    1) or ``"notes"`` (phase 2) -- the file-level ``phase`` field, matching every mark's own
    ``"phase"`` key. Writes ``{"version": 1, "phase": phase_name, "marks": [...]}``
    (bin/review/apply.py's convention -- see tests/review/fixtures/marks-phase1.json),
    marks pretty-printed and sorted by (scope.from, id) for stable diffs, atomically (tmp
    file + rename)."""
    existing = load_marks(path)
    kept = [m for m in existing if m.get("source") != "rule"]
    merged = kept + list(new_rule_marks)
    merged.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    doc = {"version": 1, "phase": phase_name, "marks": merged}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)
    return merged
