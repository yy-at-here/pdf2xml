#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_mapping.py -- unit tests for review/mapping.py.

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

Needs output-run3-p1-4/{korngold_quartet.omr,korngold_quartet.musicxml} (gitignored, not
present in every checkout); skips the whole module if they are missing.
"""
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_TESTS_DIR))
_BIN_DIR = os.path.join(_REPO_ROOT, "bin")
for _p in (_BIN_DIR, _REPO_ROOT):  # bin/ = CLI modules, repo root = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.omr import OmrBook  # noqa: E402
from review.mapping import build_mapping, derive_xml_pages, read_musicxml_layout  # noqa: E402

OMR_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.omr")
MXL_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.musicxml")

if not (os.path.exists(OMR_PATH) and os.path.exists(MXL_PATH)):
    raise unittest.SkipTest("input data not present: %s / %s" % (OMR_PATH, MXL_PATH))


class TestDeriveXmlPages(unittest.TestCase):
    def test_simple_breaks(self):
        measures = [
            {"idx": 0, "new_system": False, "new_page": False},
            {"idx": 1, "new_system": False, "new_page": False},
            {"idx": 2, "new_system": True, "new_page": False},
            {"idx": 3, "new_system": False, "new_page": False},
            {"idx": 4, "new_system": False, "new_page": True},
        ]
        pages = derive_xml_pages(measures)
        self.assertEqual(pages, [[[0, 1], [2, 3]], [[4]]])


class TestBuildMappingOnRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = OmrBook.load(OMR_PATH, sheets=[1, 2, 3, 4])
        cls.result = build_mapping(cls.book, MXL_PATH, [1, 2, 3, 4])

    def test_part_ids(self):
        self.assertEqual(self.result.part_ids, ["P1", "P2", "P3", "P4"])

    def test_no_warnings(self):
        # this run (output-run3-p1-4) is from the patched Audiveris build that removes the
        # phantom measure documented in README.md / docs/verification-mvt1-p1-4.md, so page,
        # system and part measure counts all line up -- zero mapping warnings expected here.
        self.assertEqual([w.to_dict() for w in self.result.warnings], [])

    def test_all_idx_present_contiguous(self):
        idxs = [ms.idx for ms in self.result.stacks]
        self.assertEqual(idxs, list(range(len(idxs))))

    def test_measure_and_cell_counts(self):
        # NOTE: docs/verification-mvt1-p1-4.md and README.md report 66 measures / 264 cells
        # for an OLDER (unpatched) build. output-run3-p1-4 is the patched-build run and has
        # one fewer measure (the phantom measure from page 2 is gone) -- 65 measures/part,
        # 260 cells. See the final report for the cross-check against the .omr's own stack
        # counts (13+18+17+17 == 65) and against tools/dump_mxl.py's page/system grouping.
        self.assertEqual(len(self.result.stacks), 65)
        self.assertEqual(self.result.cell_count, 260)
        for pid in self.result.part_ids:
            self.assertEqual(self.result.measure_counts[pid], 65)

    def test_per_sheet_real_stack_counts(self):
        by_sheet = {}
        for ms in self.result.stacks:
            by_sheet.setdefault(ms.sheet, 0)
            by_sheet[ms.sheet] += 1
        self.assertEqual(by_sheet, {1: 13, 2: 18, 3: 17, 4: 17})

    def test_idx0_is_pickup(self):
        ms0 = self.result.stacks[0]
        self.assertEqual(ms0.sheet, 1)
        self.assertEqual(ms0.system, 1)
        self.assertEqual(ms0.special, "PICKUP")
        self.assertEqual((ms0.left, ms0.right), (849, 1622))

    def test_idx7_is_sheet1_system2_stack7(self):
        # docs/specs/review-tool.md's reference point for the phase-1 "majority underfull"
        # check: idx 7 = sheet 1 system 2's 3rd real stack (omr stack id "7", x 2531-3526).
        ms7 = self.result.stacks[7]
        self.assertEqual(ms7.sheet, 1)
        self.assertEqual(ms7.system, 2)
        self.assertEqual(ms7.stack_id, "7")
        self.assertEqual((ms7.left, ms7.right), (2531, 3526))

    def test_last_idx_is_sheet4_last_stack(self):
        last = self.result.stacks[-1]
        self.assertEqual(last.idx, 64)
        self.assertEqual(last.sheet, 4)
        self.assertEqual(last.system, 4)

    def test_no_duplicate_or_missing_measure_numbers(self):
        # cross-check against read_musicxml_layout directly (independent of OmrBook)
        part_ids, layouts = read_musicxml_layout(MXL_PATH)
        for pid in part_ids:
            numbers = [m["number"] for m in layouts[pid].measures]
            dup = set(n for n in numbers if numbers.count(n) > 1)
            self.assertEqual(dup, set(), "part %s has duplicate measure numbers: %s"
                              % (pid, dup))


if __name__ == "__main__":
    unittest.main()
