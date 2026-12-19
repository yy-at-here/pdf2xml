#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_check.py -- (re)run the rule-based machine checks against a base MusicXML and
merge the result into an existing review_prepare.py run's phase{1,2}/marks.json.

Python 3.8 / stdlib only.

Usage::

    python3 bin/review_check.py --run runs/korngold_quartet/p1-4 --phase 1
    python3 bin/review_check.py --run runs/korngold_quartet/p1-4 --phase 2 [--xml PATH]

``--run`` is a directory already built by bin/review_prepare.py (must contain manifest.json).
The .omr path and sheet range are always taken from manifest.json -- the OMR-derived
stack<->idx mapping does not change across phases, only the MusicXML content does. ``--xml``
overrides which MusicXML is scored (default: manifest.json's ``source.musicxml``); pass e.g.
``phase2/base.musicxml`` after a phase-1 freeze.

Phase 2 skips the UNDERFULL/OVERFULL duration check for any idx already covered by a mark in
phase1/marks.json (whatever its source -- ai, rule, or a human hint), matching review-tool.md
§6's "AI が ok と言ったのに拍が合わないセルは再確認に回す" but not double-reporting a
structural issue phase 1 already flagged as a note-level one.

Only ``source == "rule"`` marks in the target phase's marks.json are replaced; every other
mark (ai / ai+rule / hint) already there is left untouched.
"""

import argparse
import json
import os
import sys

_BIN_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_BIN_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)  # the review/ package lives at the repo root

from review.apply import ApplyError, resolve_source  # noqa: E402
from review.checks import (explained_idxs, load_marks, phase1_checks,  # noqa: E402
                            phase2_checks, write_rule_marks)
from review.mapping import build_mapping  # noqa: E402
from review.omr import OmrBook  # noqa: E402
from review.score import Score  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True, help="run directory built by review_prepare.py")
    ap.add_argument("--phase", required=True, type=int, choices=[1, 2])
    ap.add_argument("--xml", default=None,
                     help="MusicXML to check (default: manifest.json's source.musicxml)")
    args = ap.parse_args(argv)

    run_dir = os.path.abspath(args.run)
    manifest_path = os.path.join(run_dir, "manifest.json")
    if not os.path.exists(manifest_path):
        print("error: %s not found (run bin/review_prepare.py first)" % manifest_path,
              file=sys.stderr)
        return 2
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    # source.* is run-dir-relative (new manifests) or repo-root-relative (older ones);
    # resolve_source() tries both.
    try:
        omr_path = resolve_source(manifest, run_dir, "omr")
        xml_path = (os.path.abspath(args.xml) if args.xml
                    else resolve_source(manifest, run_dir, "musicxml"))
    except ApplyError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    sheet_numbers = [s["sheet"] for s in manifest["sheets"]]

    print("loading .omr (%s, sheets %s) ..." % (omr_path, sheet_numbers))
    book = OmrBook.load(omr_path, sheet_numbers)
    print("mapping against %s ..." % xml_path)
    mapping_result = build_mapping(book, xml_path, sheet_numbers)
    for w in mapping_result.warnings:
        print("  ! mapping warning: %s" % w.to_dict())

    score = Score.load(xml_path)

    phase_dir = os.path.join(run_dir, "phase%d" % args.phase)
    os.makedirs(phase_dir, exist_ok=True)
    marks_path = os.path.join(phase_dir, "marks.json")

    if args.phase == 1:
        marks = phase1_checks(score, mapping_result)
        phase_name = "structure"
    else:
        prior = load_marks(os.path.join(run_dir, "phase1", "marks.json"))
        explained = explained_idxs(prior)
        marks = phase2_checks(score, mapping_result, explained)
        phase_name = "notes"

    merged = write_rule_marks(marks_path, marks, phase_name)
    by_cat = {}
    for m in marks:
        by_cat[m["category"]] = by_cat.get(m["category"], 0) + 1
    print("phase %d: %d new rule mark(s) %s; %s now has %d mark(s) total (%d non-rule kept)"
          % (args.phase, len(marks), by_cat, marks_path, len(merged),
             len(merged) - len(marks)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
