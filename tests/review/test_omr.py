#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_omr.py -- unit tests for review/omr.py.

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

Needs output-run3-p1-4/korngold_quartet.omr (gitignored, not present in every checkout);
skips the whole module if it is missing.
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

from review.omr import OmrBook, parse_sheet_spec, _interp_y  # noqa: E402

OMR_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.omr")

if not os.path.exists(OMR_PATH):
    raise unittest.SkipTest("input data not present: %s" % OMR_PATH)


class TestParseSheetSpec(unittest.TestCase):
    def test_range(self):
        self.assertEqual(parse_sheet_spec("1-4"), [1, 2, 3, 4])

    def test_list(self):
        self.assertEqual(parse_sheet_spec("1,3,4"), [1, 3, 4])

    def test_single(self):
        self.assertEqual(parse_sheet_spec("2"), [2])

    def test_mixed_and_dedup(self):
        self.assertEqual(parse_sheet_spec("1-2, 2-3, 5"), [1, 2, 3, 5])


class TestInterpY(unittest.TestCase):
    def test_interpolate_between(self):
        pts = [(0.0, 0.0), (10.0, 10.0)]
        self.assertAlmostEqual(_interp_y(pts, 5.0), 5.0)

    def test_extrapolate_left(self):
        pts = [(10.0, 10.0), (20.0, 20.0)]
        self.assertAlmostEqual(_interp_y(pts, 0.0), 0.0)

    def test_extrapolate_right(self):
        pts = [(0.0, 0.0), (10.0, 10.0)]
        self.assertAlmostEqual(_interp_y(pts, 20.0), 20.0)

    def test_unsorted_input(self):
        pts = [(10.0, 10.0), (0.0, 0.0), (20.0, 20.0)]
        self.assertAlmostEqual(_interp_y(pts, 15.0), 15.0)


class TestOmrBookSheet1(unittest.TestCase):
    """Fixed-value checks against the coordinates confirmed by hand on p.1 (see
    docs/specs/review-tool.md and review/omr.py's module docstring)."""

    @classmethod
    def setUpClass(cls):
        cls.book = OmrBook.load(OMR_PATH, sheets=[1, 2, 3, 4])

    def test_available_sheets(self):
        avail = OmrBook.available_sheet_numbers(OMR_PATH)
        self.assertEqual(avail, [1, 2, 3, 4])

    def test_picture_size(self):
        for n in (1, 2, 3, 4):
            self.assertEqual(self.book.picture_size(n), (5063, 7136))

    def test_sheet1_system_count(self):
        self.assertEqual(len(self.book.systems(1)), 3)

    def test_sheet1_system1_stacks(self):
        system = self.book.systems(1)[0]
        self.assertEqual(system.id, 1)
        real = system.real_stacks()
        self.assertEqual(len(real), 5)
        self.assertEqual((real[0].left, real[0].right, real[0].special),
                          (849, 1622, "PICKUP"))
        self.assertEqual((real[4].left, real[4].right), (3870, 4714))
        # a CAUTIONARY stack follows the last real one and is excluded by real_stacks()
        self.assertTrue(any(s.special == "CAUTIONARY" for s in system.stacks))

    def test_sheet1_system2_stacks(self):
        system = self.book.systems(1)[1]
        self.assertEqual(system.id, 2)
        real = system.real_stacks()
        self.assertEqual(len(real), 4)
        expected = [(315, 1532), (1525, 2532), (2531, 3526), (3523, 4713)]
        got = [(s.left, s.right) for s in real]
        self.assertEqual(got, expected)
        cautionary = [s for s in system.stacks if s.special == "CAUTIONARY"]
        self.assertEqual(len(cautionary), 1)
        self.assertEqual((cautionary[0].left, cautionary[0].right), (4709, 4812))

    def test_sheet1_system3_stacks(self):
        system = self.book.systems(1)[2]
        self.assertEqual(system.id, 3)
        real = system.real_stacks()
        self.assertEqual(len(real), 4)
        self.assertEqual((real[0].left, real[0].right), (314, 1522))
        self.assertEqual((real[-1].left, real[-1].right), (3688, 4710))

    def test_sheet1_system2_staff_y(self):
        system = self.book.systems(1)[1]
        expected = {
            "P1": (2994, 3147),
            "P2": (3389, 3536),
            "P3": (3762, 3910),
            "P4": (4141, 4285),
        }
        for pid, (y_top, y_bottom) in expected.items():
            staff = system.parts[pid]
            self.assertEqual(round(staff.y_top), y_top, "y_top of %s" % pid)
            self.assertEqual(round(staff.y_bottom), y_bottom, "y_bottom of %s" % pid)

    def test_sheet1_system2_part_order(self):
        system = self.book.systems(1)[1]
        self.assertEqual(system.part_order, ["P1", "P2", "P3", "P4"])

    def test_sheet1_abnormal_measures(self):
        # system 1, part P1 has <measure id="2" abnormal="true"> and id="3" abnormal="true">
        system = self.book.systems(1)[0]
        self.assertEqual(system.parts["P1"].abnormal_ids, {"2", "3"})
        self.assertEqual(system.parts["P4"].abnormal_ids, set())

    def test_real_stack_totals_per_sheet(self):
        totals = {}
        for n in (1, 2, 3, 4):
            total = sum(len(s.real_stacks()) for s in self.book.systems(n))
            totals[n] = total
        self.assertEqual(totals, {1: 13, 2: 18, 3: 17, 4: 17})

    def test_interline_positive_and_reasonable(self):
        system = self.book.systems(1)[1]
        for pid, staff in system.parts.items():
            il = staff.interline
            self.assertGreater(il, 0)
            # scale.xml said interline main=36px at 600dpi; allow generous slack
            self.assertTrue(30 <= il <= 45, "interline for %s = %r" % (pid, il))


if __name__ == "__main__":
    unittest.main()
