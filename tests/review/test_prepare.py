#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_prepare.py -- integration tests for bin/review_prepare.py / review_check.py.

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

Runs the actual CLIs as subprocesses (the way a human/CI would) against a scratch output
directory, using only sheet 1 (13 measures) to keep this fast (a few seconds) -- the full
4-sheet run is exercised manually / by bin/review_prepare.py's own final report, and its
mapping correctness is covered by tests/review/test_mapping.py. Skips if the input data
(gitignored, not present in every checkout) is missing.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_TESTS_DIR))
_BIN_DIR = os.path.join(_REPO_ROOT, "bin")

OMR_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.omr")
MXL_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.musicxml")

if not (os.path.exists(OMR_PATH) and os.path.exists(MXL_PATH)):
    raise unittest.SkipTest("input data not present: %s / %s" % (OMR_PATH, MXL_PATH))


def _run(args, cwd=_REPO_ROOT):
    r = subprocess.run([sys.executable] + args, cwd=cwd, capture_output=True, text=True,
                        timeout=120)
    return r


class TestReviewPrepareCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_dir = os.path.join(cls.tmp.name, "run")
        script = os.path.join(_BIN_DIR, "review_prepare.py")
        cls.first = _run([script, "--omr", OMR_PATH, "--musicxml", MXL_PATH,
                           "--out", cls.out_dir, "--sheets", "1"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_exit_zero(self):
        self.assertEqual(self.first.returncode, 0, self.first.stderr)

    def test_manifest_and_cells_written(self):
        self.assertTrue(os.path.exists(os.path.join(self.out_dir, "manifest.json")))
        self.assertTrue(os.path.exists(os.path.join(self.out_dir, "cells.json")))
        self.assertTrue(os.path.exists(os.path.join(self.out_dir, "phase1", "marks.json")))

    def test_manifest_shape(self):
        with open(os.path.join(self.out_dir, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        # source.musicxml / source.omr must be bare path strings (not {path,sha256}),
        # relative to the run directory -- review/apply.py's resolve_manifest_path()
        # reads them directly.
        for key, expected in (("musicxml", MXL_PATH), ("omr", OMR_PATH)):
            rel = manifest["source"][key]
            self.assertIsInstance(rel, str)
            self.assertFalse(os.path.isabs(rel), rel)
            self.assertEqual(os.path.normpath(os.path.join(self.out_dir, rel)),
                             os.path.normpath(expected))
        self.assertIn("musicxmlSha256", manifest["source"])
        self.assertIn("omrSha256", manifest["source"])
        self.assertEqual([p["id"] for p in manifest["parts"]], ["P1", "P2", "P3", "P4"])
        self.assertEqual(manifest["cellCount"], 52)  # sheet 1 only: 13 measures x 4 parts
        # sheet 1 alone vs the full 4-page MusicXML is a known, expected mismatch (this test
        # deliberately only fetches sheet 1 to stay fast) -- assert the warning fires rather
        # than hiding it.
        kinds = [w["kind"] for w in manifest["mappingWarnings"]]
        self.assertIn("sheet-page-count-mismatch", kinds)

    def test_cells_json_shape_and_count(self):
        with open(os.path.join(self.out_dir, "cells.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(len(doc["cells"]), 52)
        self.assertEqual(len(doc["stacks"]), 13)
        cell = doc["cells"]["P1:0"]
        for field in ("idx", "part", "bbox", "pctOfSystem", "pctOfPage", "staffLines",
                      "crops", "hash", "status", "expected", "actual", "content"):
            self.assertIn(field, cell)
        self.assertEqual(len(cell["staffLines"]), 5)
        self.assertIsNotNone(cell["hash"], "review.score.Score was available; content should "
                                            "be filled in, not null")

    def test_crops_written(self):
        ai_files = glob.glob(os.path.join(self.out_dir, "crops", "ai", "*"))
        ui_files = glob.glob(os.path.join(self.out_dir, "crops", "ui", "*"))
        # sheet 1: 52 cells + 13 stacks + 3 systems = 68 ai targets; ui adds 1 page = 69
        self.assertEqual(len(ai_files), 68)
        self.assertEqual(len(ui_files), 69)

    def test_rerun_without_force_skips_existing_crops(self):
        script = os.path.join(_BIN_DIR, "review_prepare.py")
        second = _run([script, "--omr", OMR_PATH, "--musicxml", MXL_PATH,
                       "--out", self.out_dir, "--sheets", "1"])
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped 137", second.stdout.replace("\n", " "))
        self.assertIn("wrote 0,", second.stdout)

    def test_rerun_with_force_regenerates(self):
        script = os.path.join(_BIN_DIR, "review_prepare.py")
        third = _run([script, "--omr", OMR_PATH, "--musicxml", MXL_PATH,
                      "--out", self.out_dir, "--sheets", "1", "--force"])
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertIn("wrote 137,", third.stdout)
        self.assertIn("skipped 0 ", third.stdout)

    def test_idempotent_cell_content(self):
        with open(os.path.join(self.out_dir, "cells.json"), encoding="utf-8") as f:
            doc_a = json.load(f)
        script = os.path.join(_BIN_DIR, "review_prepare.py")
        _run([script, "--omr", OMR_PATH, "--musicxml", MXL_PATH,
              "--out", self.out_dir, "--sheets", "1"])
        with open(os.path.join(self.out_dir, "cells.json"), encoding="utf-8") as f:
            doc_b = json.load(f)
        self.assertEqual(doc_a["cells"], doc_b["cells"])
        self.assertEqual(doc_a["stacks"], doc_b["stacks"])


class TestReviewCheckCli(unittest.TestCase):
    """review_check.py re-runs the rule checks against an already-prepared run directory."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_dir = os.path.join(cls.tmp.name, "run")
        prepare = os.path.join(_BIN_DIR, "review_prepare.py")
        r = _run([prepare, "--omr", OMR_PATH, "--musicxml", MXL_PATH,
                  "--out", cls.out_dir, "--sheets", "1"])
        assert r.returncode == 0, r.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _marks_path(self, phase):
        return os.path.join(self.out_dir, "phase%d" % phase, "marks.json")

    def test_phase1_rerun_is_idempotent(self):
        script = os.path.join(_BIN_DIR, "review_check.py")
        with open(self._marks_path(1), encoding="utf-8") as f:
            before = json.load(f)
        r = _run([script, "--run", self.out_dir, "--phase", "1"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self._marks_path(1), encoding="utf-8") as f:
            after = json.load(f)
        self.assertEqual(before, after)

    def test_phase2_writes_marks_and_keeps_non_rule(self):
        # seed phase2/marks.json with a fake ai mark, then make sure phase 2 keeps it
        os.makedirs(os.path.join(self.out_dir, "phase2"), exist_ok=True)
        seed = [{"id": "p2-0000-P1-a1", "phase": "notes",
                 "scope": {"parts": ["P1"], "from": 0, "to": 0}, "baseHash": {},
                 "source": "ai", "category": "pitch", "confidence": 0.9,
                 "reason": "seeded ai mark", "evidence": {}, "proposal": None,
                 "supersedes": None}]
        with open(self._marks_path(2), "w", encoding="utf-8") as f:
            json.dump(seed, f)

        script = os.path.join(_BIN_DIR, "review_check.py")
        r = _run([script, "--run", self.out_dir, "--phase", "2"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self._marks_path(2), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["phase"], "notes")
        marks = doc["marks"]
        sources = set(m["source"] for m in marks)
        self.assertIn("ai", sources)
        self.assertIn("rule", sources)
        ai_marks = [m for m in marks if m["source"] == "ai"]
        self.assertEqual(ai_marks[0]["id"], "p2-0000-P1-a1")


if __name__ == "__main__":
    unittest.main()
