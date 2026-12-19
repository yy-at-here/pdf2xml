#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_checks.py -- unit tests for review/checks.py.

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

Uses output-run3-p1-4/{korngold_quartet.omr,korngold_quartet.musicxml} (gitignored) via
review/score.py, review/omr.py and review/mapping.py; skips the whole module if the input
data or review.score is unavailable.
"""
import json
import os
import sys
import tempfile
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_TESTS_DIR))
_BIN_DIR = os.path.join(_REPO_ROOT, "bin")
for _p in (_BIN_DIR, _REPO_ROOT):  # bin/ = CLI modules, repo root = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.omr import OmrBook  # noqa: E402
from review.mapping import build_mapping  # noqa: E402
import review.checks as checks  # noqa: E402

OMR_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.omr")
MXL_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.musicxml")

if not (os.path.exists(OMR_PATH) and os.path.exists(MXL_PATH)):
    raise unittest.SkipTest("input data not present: %s / %s" % (OMR_PATH, MXL_PATH))

try:
    from review.score import Score
except ImportError:
    Score = None

if Score is None:
    raise unittest.SkipTest("review.score.Score is not available yet")


class TestMarkIdAllocator(unittest.TestCase):
    def test_counts_per_idx_and_part(self):
        ids = checks.MarkIdAllocator()
        self.assertEqual(ids.next(1, 7, "ALL"), "p1-0007-ALL-r1")
        self.assertEqual(ids.next(1, 7, "ALL"), "p1-0007-ALL-r2")
        self.assertEqual(ids.next(2, 7, "P3"), "p2-0007-P3-r1")
        self.assertEqual(ids.next(1, 8, "ALL"), "p1-0008-ALL-r1")


class TestDiff(unittest.TestCase):
    def test_ok_is_none(self):
        self.assertIsNone(checks._diff({"status": "OK", "expected": "4", "actual": "4"}))

    def test_underfull(self):
        d = checks._diff({"status": "UNDERFULL", "expected": "4", "actual": "3"})
        self.assertEqual(d, -1)

    def test_overfull(self):
        d = checks._diff({"status": "OVERFULL", "expected": "3", "actual": "4"})
        self.assertEqual(d, 1)


class TestPhase1OnRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = OmrBook.load(OMR_PATH, sheets=[1, 2, 3, 4])
        cls.mapping = build_mapping(cls.book, MXL_PATH, [1, 2, 3, 4])
        cls.score = Score.load(MXL_PATH)
        cls.marks = checks.phase1_checks(cls.score, cls.mapping)

    def test_marks_are_rule_sourced_and_have_no_proposal(self):
        self.assertGreater(len(self.marks), 0)
        for m in self.marks:
            self.assertEqual(m["source"], "rule")
            self.assertIsNone(m["proposal"])
            self.assertIsNone(m["supersedes"])

    def test_idx7_flagged_as_majority_underfull(self):
        # docs/specs/review-tool.md's key example: idx 7 is printed as 3/4 in all 4 staves;
        # the XML keeps 4/4 for P1/P2/P4 (each 1 quarter short) while P3 happens to read as
        # a full 4/4 bar. A "require every part to agree" rule would miss this; the
        # "majority of parts share the same diff" rule (r1) must catch it.
        idx7 = [m for m in self.marks if m["scope"]["from"] == 7 and m["scope"]["to"] == 7]
        self.assertTrue(idx7, "expected at least one phase-1 mark at idx 7")
        r1 = [m for m in idx7 if "P3" in m["reason"] and "OK" in m["reason"]]
        self.assertTrue(r1, "expected a mark whose reason shows P3 as OK amid the others' "
                            "shortfall; got: %s" % [m["reason"] for m in idx7])
        mark = r1[0]
        self.assertEqual(mark["category"], "time-signature")
        self.assertEqual(sorted(mark["scope"]["parts"]), ["P1", "P2", "P3", "P4"])
        self.assertIn("P3:7", mark["baseHash"])
        self.assertEqual(mark["baseHash"]["P3:7"], self.score.cell_hash("P3", 7))

    def test_idx0_pickup_not_flagged_by_r1(self):
        # idx 0 is implicit="yes" (pickup/anacrusis) in all 4 parts, so every part is
        # UNDERFULL by construction -- that is normal, not a time-signature symptom, and
        # must not produce an r1 mark (coordinator feedback: this used to false-positive).
        idx0 = [m for m in self.marks if m["scope"]["from"] == 0 and m["scope"]["to"] == 0]
        self.assertEqual(idx0, [], "idx 0 (pickup measure) must not be flagged: %s"
                          % [(m["id"], m["reason"]) for m in idx0])

    def test_idx19_symbol_only_difference_not_flagged_by_r2(self):
        # idx 19: P1's <time symbol="common"> vs P2/P3/P4's plain <time> with the same
        # beats/beat-type (4/4) -- a notation-style difference, not a different meter, so
        # r2 (which used to key on (time, timeSymbol)) must not fire for it. idx 19 legitimately
        # still gets an r1 mark (a real majority-underfull further into the bar), so assert on
        # the *category* of marks there instead of "no marks at all".
        for pid in self.score.part_ids:
            self.assertEqual(self.score.cell_content(pid, 19)["attributes"]["time"], "4/4")
        idx19 = [m for m in self.marks if m["scope"]["from"] == 19 and m["scope"]["to"] == 19]
        symbol_only = [m for m in idx19 if "拍子記号" in m["reason"] and "食い違" in m["reason"]]
        self.assertEqual(symbol_only, [],
                          "idx 19 must not get an r2 (encoded time mismatch) mark since "
                          "beats/beat-type agree across parts (only timeSymbol differs): %s"
                          % [(m["id"], m["reason"]) for m in symbol_only])

    def test_r2_ignores_symbol_but_still_catches_real_meter_mismatch(self):
        # idx 14/45/46/47/55 (per the coordinator's spot check) have parts genuinely on
        # different beats/beat-type (e.g. "3/4" vs "4/4"), not just a different symbol --
        # those must still be caught.
        for idx in (14, 45, 46, 47, 55):
            got = [m for m in self.marks if m["scope"]["from"] == idx
                   and m["scope"]["to"] == idx and m["category"] == "time-signature"]
            self.assertTrue(got, "expected a time-signature mark at idx %d" % idx)

    def test_mark_ids_are_well_formed(self):
        import re
        pat = re.compile(r"^p1-\d{4}-(ALL|P\d)-r\d+$")
        for m in self.marks:
            self.assertRegex(m["id"], pat)

    def test_no_duplicate_ids(self):
        ids = [m["id"] for m in self.marks]
        self.assertEqual(len(ids), len(set(ids)))


class TestPhase2OnRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = OmrBook.load(OMR_PATH, sheets=[1, 2, 3, 4])
        cls.mapping = build_mapping(cls.book, MXL_PATH, [1, 2, 3, 4])
        cls.score = Score.load(MXL_PATH)
        cls.phase1_marks = checks.phase1_checks(cls.score, cls.mapping)
        cls.explained = checks.explained_idxs(cls.phase1_marks)
        cls.marks = checks.phase2_checks(cls.score, cls.mapping, cls.explained)

    def test_idx7_p3_not_re_flagged_for_duration(self):
        # P3 at idx 7 is OK (fully filled) -- and even if it weren't, idx 7 is already
        # explained by the phase-1 mark, so phase 2 must not also emit a duration mark there.
        dup = [m for m in self.marks
               if m["category"] == "duration" and m["scope"]["from"] == 7
               and "P3" in m["scope"]["parts"]]
        self.assertEqual(dup, [])

    def test_duration_marks_correspond_to_non_ok_cells_outside_explained_idxs(self):
        got_idx_parts = set()
        for m in self.marks:
            if m["category"] != "duration":
                continue
            self.assertEqual(len(m["scope"]["parts"]), 1)
            got_idx_parts.add((m["scope"]["from"], m["scope"]["parts"][0]))
        for idx in range(self.mapping.stacks[-1].idx + 1):
            if idx in self.explained:
                continue
            for pid in self.mapping.part_ids:
                if idx >= self.score.measure_count(pid):
                    continue
                st = self.score.fill_status(pid, idx)
                should_flag = st["status"] in ("UNDERFULL", "OVERFULL")
                # a pickup (implicit) measure being short of a full bar is normal and must
                # not be flagged; OVERFULL still flags even when implicit.
                if st["status"] == "UNDERFULL" and checks._is_implicit(self.score, pid, idx):
                    should_flag = False
                self.assertEqual((idx, pid) in got_idx_parts, should_flag,
                                  "mismatch at idx=%d part=%s status=%s"
                                  % (idx, pid, st["status"]))

    def test_idx0_pickup_underfull_not_flagged_but_would_flag_overfull(self):
        # idx 0 is implicit="yes" (pickup) in all 4 parts and all 4 are UNDERFULL -- none of
        # them should produce a duration mark (coordinator feedback: this used to
        # false-positive once r1 stopped absorbing idx 0 via explained_idxs).
        idx0_duration = [m for m in self.marks
                          if m["category"] == "duration" and m["scope"]["from"] == 0]
        self.assertEqual(idx0_duration, [])
        for pid in self.score.part_ids:
            self.assertTrue(checks._is_implicit(self.score, pid, 0))
            self.assertEqual(self.score.fill_status(pid, 0)["status"], "UNDERFULL")

        # OVERFULL at an implicit measure must still be flagged -- exercised directly against
        # phase2_checks with a tiny fake score/mapping (no real OVERFULL pickup measure exists
        # in p1-4 to assert this against end-to-end).
        class _Elem(object):
            def __init__(self, attrib):
                self._attrib = attrib

            def get(self, key, default=None):
                return self._attrib.get(key, default)

        class _FakeScore(object):
            part_ids = ["P1"]

            def measure_count(self, pid):
                return 1

            def measure(self, pid, idx):
                return _Elem({"implicit": "yes"})

            def fill_status(self, pid, idx):
                return {"status": "OVERFULL", "expected": "4", "actual": "5"}

            def cell_hash(self, pid, idx):
                return "deadbeef"

        class _FakeMappedStack(object):
            idx = 0
            abnormal_parts = []

        class _FakeMapping(object):
            part_ids = ["P1"]
            stacks = [_FakeMappedStack()]

        fake_marks = checks.phase2_checks(_FakeScore(), _FakeMapping(), explained=set())
        overfull_marks = [m for m in fake_marks if m["category"] == "duration"]
        self.assertEqual(len(overfull_marks), 1,
                          "an OVERFULL implicit measure must still produce a duration mark")

    def test_abnormal_marks_reference_omr_stack_id(self):
        abnormal_marks = [m for m in self.marks if m["category"] == "structure-suspect"]
        for m in abnormal_marks:
            self.assertIn("abnormal", m["reason"])
            self.assertIn("スタックid=", m["reason"])


class TestMarksIO(unittest.TestCase):
    def test_write_rule_marks_preserves_non_rule_and_replaces_rule(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "marks.json")
            existing = [
                {"id": "p1-0001-ALL-r1", "phase": "structure",
                 "scope": {"parts": ["P1"], "from": 1, "to": 1}, "baseHash": {},
                 "source": "rule", "category": "duration", "confidence": 0.1,
                 "reason": "old rule mark, should be dropped", "evidence": {},
                 "proposal": None, "supersedes": None},
                {"id": "p1-0002-P2-a1", "phase": "structure",
                 "scope": {"parts": ["P2"], "from": 2, "to": 2}, "baseHash": {},
                 "source": "ai", "category": "pitch", "confidence": 0.9,
                 "reason": "ai mark, must survive", "evidence": {},
                 "proposal": None, "supersedes": None},
            ]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(existing, f)

            new_rule = [
                {"id": "p1-0001-ALL-r1", "phase": "structure",
                 "scope": {"parts": ["P1"], "from": 1, "to": 1}, "baseHash": {},
                 "source": "rule", "category": "duration", "confidence": 0.5,
                 "reason": "new rule mark", "evidence": {}, "proposal": None,
                 "supersedes": None},
            ]
            merged = checks.write_rule_marks(path, new_rule, "structure")
            self.assertEqual(len(merged), 2)
            by_id = {m["id"]: m for m in merged}
            self.assertEqual(by_id["p1-0001-ALL-r1"]["reason"], "new rule mark")
            self.assertEqual(by_id["p1-0002-P2-a1"]["source"], "ai")

            reloaded = checks.load_marks(path)
            self.assertEqual(len(reloaded), 2)

            # on-disk shape must match review/apply.py's convention (see
            # tests/review/fixtures/marks-phase1.json): {"version","phase","marks"}, not a
            # bare list -- even though load_marks() also accepts a bare list for reading.
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw["version"], 1)
            self.assertEqual(raw["phase"], "structure")
            self.assertEqual(len(raw["marks"]), 2)

    def test_load_marks_missing_file_returns_empty(self):
        self.assertEqual(checks.load_marks("/no/such/path/marks.json"), [])

    def test_load_marks_accepts_bare_list_for_backward_compat(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "marks.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump([{"id": "x", "scope": {"from": 0, "to": 0}}], f)
            self.assertEqual(len(checks.load_marks(path)), 1)


if __name__ == "__main__":
    unittest.main()
