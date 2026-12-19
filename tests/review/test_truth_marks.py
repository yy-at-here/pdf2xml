#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_truth_marks.py -- unit/integration tests for bin/review_truth_marks.py.

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

Uses output-run3-p1-4/korngold_quartet.musicxml and
runs/korngold_quartet/p1-4/truth/page-1.json (both gitignored/large or produced by an
earlier verification pass -- not guaranteed to exist in every checkout); skips the whole
module if either is missing.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_TESTS_DIR))
_BIN_DIR = os.path.join(_REPO_ROOT, "bin")
for _p in (_BIN_DIR, _REPO_ROOT):  # bin/ = CLI modules, repo root = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

MXL_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.musicxml")
TRUTH_PATH = os.path.join(_REPO_ROOT, "runs", "korngold_quartet", "p1-4",
                          "truth", "page-1.json")

if not (os.path.exists(MXL_PATH) and os.path.exists(TRUTH_PATH)):
    raise unittest.SkipTest("input data not present: %s / %s" % (MXL_PATH, TRUTH_PATH))

import review_truth_marks as truth_marks                              # noqa: E402
from review.score import Score                                        # noqa: E402
from review.apply import apply, freeze                                # noqa: E402


def _load_truth():
    with open(TRUTH_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


class TestBuildTruthMarks(unittest.TestCase):
    """docs/specs/review-tool.md p.1 の既知の構造差（idx 7 の拍子、P3 idx 10-12 の
    音部記号）が期待どおりのマークになるかを、実データで確認する。"""

    @classmethod
    def setUpClass(cls):
        cls.score = Score.load(MXL_PATH)
        cls.truth_doc = _load_truth()
        cls.marks = truth_marks.build_truth_marks(
            cls.score, cls.truth_doc, idx_filter=set(range(0, 13)))

    def test_five_marks_for_page1_idx0_12(self):
        ids = sorted(m["id"] for m in self.marks)
        self.assertEqual(ids, [
            "p1-0007-ALL-t1", "p1-0010-P3-t1", "p1-0011-P3-t1",
            "p1-0012-P3-t1", "p1-0012-P4-t1",
        ])

    def test_idx7_is_a_single_stack_mark_for_all_parts(self):
        m = next(m for m in self.marks if m["id"] == "p1-0007-ALL-t1")
        self.assertEqual(sorted(m["scope"]["parts"]), ["P1", "P2", "P3", "P4"])
        self.assertEqual(m["scope"]["from"], 7)
        self.assertEqual(m["scope"]["to"], 7)
        self.assertEqual(m["category"], "time-signature")
        self.assertEqual(m["source"], "truth")
        for pid in ("P1", "P2", "P3", "P4"):
            content = m["proposal"]["measures"][pid][0]
            self.assertEqual(content["attributes"]["time"], "3/4")
            self.assertIsNone(content["attributes"]["timeSymbol"])
            # voices は現状のまま（書き換えていない）
            self.assertEqual(content["voices"], self.score.cell_content(pid, 7)["voices"])

    def test_p3_idx11_clef_and_mid_attributes(self):
        m = next(m for m in self.marks if m["id"] == "p1-0011-P3-t1")
        self.assertEqual(m["scope"]["parts"], ["P3"])
        self.assertEqual(m["category"], "clef")
        content = m["proposal"]["measures"]["P3"][0]
        self.assertEqual(content["attributes"]["clef"], "C3")
        self.assertEqual([{"onset": e["onset"], "clef": e["clef"]}
                          for e in content["midAttributes"]], [{"onset": "4", "clef": "G2"}])

    def test_p4_idx12_removes_ghost_mid_attribute(self):
        m = next(m for m in self.marks if m["id"] == "p1-0012-P4-t1")
        content = m["proposal"]["measures"]["P4"][0]
        self.assertEqual(content["midAttributes"], [])

    def test_all_marks_have_base_hash_matching_current_score(self):
        for m in self.marks:
            for cell_key, want in m["baseHash"].items():
                pid, _, idx_s = cell_key.partition(":")
                self.assertEqual(self.score.cell_hash(pid, int(idx_s)), want)


class TestApplyTruthMarks(unittest.TestCase):
    """approve 済みマークとして apply/freeze に通し、狙った attributes/midAttributes だけが
    書き換わり、それ以外のセルは触られないことを確認する。"""

    @classmethod
    def setUpClass(cls):
        score = Score.load(MXL_PATH)
        truth_doc = _load_truth()
        cls.marks = truth_marks.build_truth_marks(score, truth_doc, idx_filter=set(range(0, 13)))
        cls.decisions = [{"mark": m["id"], "action": "approve"} for m in cls.marks]
        cls.tree, cls.report = apply(MXL_PATH, cls.marks, cls.decisions)
        cls.applied_score = Score.from_tree(cls.tree)
        cls.base_score = score

    def test_no_stale_conflicts_or_errors(self):
        self.assertEqual(self.report["stale"], [])
        self.assertEqual(self.report["conflicts"], [])
        self.assertEqual(self.report["errors"], [])
        self.assertEqual(sorted(self.report["applied"]), sorted(m["id"] for m in self.marks))

    def test_target_cells_now_match_truth_attributes(self):
        truth_cells = _load_truth()["cells"]
        for pid, idx in (("P1", 7), ("P2", 7), ("P3", 7), ("P4", 7),
                        ("P3", 10), ("P3", 11), ("P3", 12), ("P4", 12)):
            content = self.applied_score.cell_content(pid, idx)
            truth = truth_cells["%s:%d" % (pid, idx)]
            self.assertEqual(content["attributes"], truth["attributes"],
                             "%s:%d attributes" % (pid, idx))

    def test_untouched_cell_is_byte_identical(self):
        # idx 0 はどのマークにも入っていないので、ハッシュが変わらないはず。
        self.assertEqual(self.base_score.cell_hash("P1", 0),
                         self.applied_score.cell_hash("P1", 0))


class TestCliAndFreezeIntegration(unittest.TestCase):
    """CLI (review_truth_marks.py) -> phase1 decisions -> review_apply.py freeze を
    subprocess で通し、docs/specs の「不一致のうち attr/midAttributes が p.1 から消える」
    という受け入れ条件を確認する。"""

    def test_cli_then_freeze_clears_structural_mismatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = os.path.join(tmp, "run")
            os.makedirs(os.path.join(run_dir, "phase1"))
            marks_path = os.path.join(run_dir, "phase1", "marks.json")

            r = subprocess.run(
                [sys.executable, os.path.join(_BIN_DIR, "review_truth_marks.py"),
                 "--xml", MXL_PATH, "--truth", TRUTH_PATH, "--out", marks_path,
                 "--idx", "0-12"],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(marks_path))

            with open(marks_path, "r", encoding="utf-8") as f:
                marks_doc = json.load(f)
            self.assertEqual(len(marks_doc["marks"]), 5)

            with open(os.path.join(run_dir, "phase1", "decisions.jsonl"), "w",
                     encoding="utf-8") as f:
                for m in marks_doc["marks"]:
                    f.write(json.dumps({"ts": "2026-01-01T00:00:00Z", "mark": m["id"],
                                        "action": "approve"}, ensure_ascii=False) + "\n")

            manifest = {
                "source": {"musicxml": os.path.relpath(MXL_PATH, _REPO_ROOT)},
                "parts": [{"id": "P1"}, {"id": "P2"}, {"id": "P3"}, {"id": "P4"}],
            }
            with open(os.path.join(run_dir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f)

            r = subprocess.run(
                [sys.executable, os.path.join(_BIN_DIR, "review_apply.py"), "freeze",
                 "--run", run_dir],
                cwd=_REPO_ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            report = json.loads(r.stdout)
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["stale"], [])
            self.assertEqual(report["conflicts"], [])

            frozen_path = os.path.join(run_dir, "phase2", "base.musicxml")
            self.assertTrue(os.path.exists(frozen_path))
            frozen = Score.load(frozen_path)
            truth_cells = _load_truth()["cells"]
            for cell_key, want in sorted(truth_cells.items()):
                pid, _, idx_s = cell_key.partition(":")
                idx = int(idx_s)
                got = frozen.cell_content(pid, idx)
                self.assertEqual(got["attributes"]["time"], want["attributes"]["time"],
                                 "%s time" % cell_key)
                self.assertEqual(got["attributes"]["clef"], want["attributes"]["clef"],
                                 "%s clef" % cell_key)


if __name__ == "__main__":
    unittest.main()
