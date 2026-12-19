#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_ai_eval.py のテスト（採点）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

正解ファイルは実データ用のものがまだ無い（別途作成中）ので、このテストは
小さな合成フィクスチャ（1 パート・数小節のミニ XML + tag の marks.json）で完結させる。
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(REPO, "bin")
for _p in (BIN, REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review import ai as ai_mod                                        # noqa: E402
from review.score import Score, write_tree_atomic                      # noqa: E402

spec = importlib.util.spec_from_file_location(
    "review_ai_eval", os.path.join(BIN, "review_ai_eval.py"))
review_ai_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review_ai_eval)


MINI_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0.3 Partwise//EN"
 "http://www.musicxml.org/dtds/partwise.dtd">
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Voice</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>2</divisions>
        <key><fifths>0</fifths></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
    </measure>
    <measure number="2">
      <attributes>
        <divisions>2</divisions>
      </attributes>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration>
        <type>quarter</type><voice>1</voice></note>
    </measure>
    <measure number="3">
      <attributes>
        <divisions>2</divisions>
      </attributes>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>4</duration>
        <type>half</type><voice>1</voice></note>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>4</duration>
        <type>half</type><voice>1</voice></note>
    </measure>
  </part>
</score-partwise>
"""


def _cell_content(sc, idx):
    return sc.cell_content("P1", idx)


class EvalFixtureTest(unittest.TestCase):
    """idx0: 誤りだがマーク無し（見逃し）。idx1: 誤りでマーク有り、提案が完全一致。
    idx2: 正しいのに誤ってマークが付く（誤マーク）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-ai-eval-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(os.path.join(self.run_dir, "phase2", "ai-runs", "t1"))
        xml_path = os.path.join(self.run_dir, "phase2", "base.musicxml")
        with io.open(xml_path, "w", encoding="utf-8") as f:
            f.write(MINI_XML)
        manifest = {"version": 1, "parts": [{"id": "P1", "name": "Violin 1"}],
                   "sheets": [], "systems": [], "source": {"musicxml": xml_path}}
        with io.open(os.path.join(self.run_dir, "manifest.json"), "w",
                     encoding="utf-8") as f:
            json.dump(manifest, f)
        with io.open(os.path.join(self.run_dir, "cells.json"), "w",
                     encoding="utf-8") as f:
            json.dump({"cells": {}, "stacks": {}}, f)

        self.sc = Score.load(xml_path)

        # truth: idx0 should be D4 x4 (base has C4 x4 -> wrong, undetected)
        #        idx1 should be E4 x4 quarter (base has D4 x4 -> wrong, and a mark exists
        #             with a proposal that matches truth exactly)
        #        idx2 truth == base (correct), but a mark exists anyway (false positive)
        truth_ev = lambda pitch, onset: {"onset": onset, "dur": "1", "type": "quarter",
                                         "dots": 0, "pitches": [pitch]}
        truth = {
            "cells": {
                "P1:0": {
                    "attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": "G2"},
                    "voices": {"1": [truth_ev("D4", "0"), truth_ev("D4", "1"),
                                     truth_ev("D4", "2"), truth_ev("D4", "3")]},
                    "certainty": "high",
                },
                "P1:1": {
                    "attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": "G2"},
                    "voices": {"1": [truth_ev("E4", "0"), truth_ev("E4", "1"),
                                     truth_ev("E4", "2"), truth_ev("E4", "3")]},
                    "certainty": "high",
                },
                "P1:2": {
                    "attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": "G2"},
                    "voices": {"1": [{"onset": "0", "dur": "2", "type": "half", "dots": 0,
                                      "pitches": ["E4"]},
                                     {"onset": "2", "dur": "2", "type": "half", "dots": 0,
                                      "pitches": ["E4"]}]},
                    "certainty": "medium",
                },
            }
        }
        self.truth_path = os.path.join(self.tmp, "truth.json")
        with io.open(self.truth_path, "w", encoding="utf-8") as f:
            json.dump(truth, f)

        proposal_1 = {
            "attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": "G2"},
            "midAttributes": [],
            "voices": {"1": [truth_ev("E4", "0"), truth_ev("E4", "1"),
                             truth_ev("E4", "2"), truth_ev("E4", "3")]},
        }
        marks_doc = {
            "version": 1, "phase": "notes",
            "marks": [
                {
                    "id": "p2-0001-P1-a1", "phase": "notes",
                    "scope": {"parts": ["P1"], "from": 1, "to": 1},
                    "baseHash": {"P1:1": self.sc.cell_hash("P1", 1)},
                    "source": "ai", "category": "pitch", "confidence": 0.9,
                    "reason": "test", "evidence": {}, "supersedes": None,
                    "proposal": {"measures": {"P1": [proposal_1]}},
                },
                {
                    "id": "p2-0002-P1-a1", "phase": "notes",
                    "scope": {"parts": ["P1"], "from": 2, "to": 2},
                    "baseHash": {"P1:2": self.sc.cell_hash("P1", 2)},
                    "source": "rule", "category": "duration", "confidence": 0.3,
                    "reason": "false positive test", "evidence": {}, "supersedes": None,
                    "proposal": None,
                },
            ],
        }
        with io.open(os.path.join(self.run_dir, "phase2", "ai-runs", "t1", "marks.json"),
                     "w", encoding="utf-8") as f:
            json.dump(marks_doc, f)
        meta = {"totalCalls": 3, "totalDurationMs": 900, "totalCostUsd": 0.03}
        with io.open(os.path.join(self.run_dir, "phase2", "ai-runs", "t1", "meta.json"),
                     "w", encoding="utf-8") as f:
            json.dump(meta, f)

    def test_evaluate_rows(self):
        truth_cells = review_ai_eval.load_truth(self.truth_path)
        rows, _doc = review_ai_eval.evaluate(self.run_dir, "t1", truth_cells)
        by_cell = dict((r["cell"], r) for r in rows)

        self.assertTrue(by_cell["P1:0"]["isWrong"])
        self.assertFalse(by_cell["P1:0"]["hasMark"])   # 見逃し

        self.assertTrue(by_cell["P1:1"]["isWrong"])
        self.assertTrue(by_cell["P1:1"]["hasMark"])
        self.assertTrue(by_cell["P1:1"]["exactMatch"])
        self.assertEqual(by_cell["P1:1"]["partialMatch"], 1.0)

        self.assertFalse(by_cell["P1:2"]["isWrong"])
        self.assertTrue(by_cell["P1:2"]["hasMark"])   # 誤マーク
        self.assertFalse(by_cell["P1:2"]["hasProposalMark"])  # rule マークで提案なし

    def test_summary_rates(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path)
        s = report["summary"]
        self.assertEqual(s["cells"], 3)
        self.assertEqual(s["wrongCells"], 2)
        self.assertEqual(s["correctCells"], 1)
        self.assertAlmostEqual(s["detectionRecall"], 0.5)   # 2件中1件検出
        self.assertAlmostEqual(s["falseMarkRate"], 1.0)     # 1件中1件誤マーク
        self.assertAlmostEqual(s["exactMatchRate"], 1.0)    # マークが付いた誤り1件中1件完全一致
        self.assertEqual(s["noProposalMarkCount"], 1)       # P1:2 の rule マーク（提案なし）
        self.assertEqual(s["tieOnlyMismatchCount"], 0)      # このフィクスチャには無い

    def test_tie_only_diff_helper(self):
        tie_diff = {"1": [{"op": "mod", "category": "tie", "old": {}, "new": {}}]}
        mixed_diff = {"1": [{"op": "mod", "category": "tie", "old": {}, "new": {}},
                            {"op": "mod", "category": "pitch", "old": {}, "new": {}}]}
        self.assertTrue(review_ai_eval._is_tie_only_diff(tie_diff))
        self.assertFalse(review_ai_eval._is_tie_only_diff(mixed_diff))
        self.assertFalse(review_ai_eval._is_tie_only_diff({}))  # 差が無いのは「タイのみ」ではない

    def test_rows_markdown_lists_every_cell(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path)
        md = review_ai_eval.render_rows_markdown(report["rows"])
        for cell in ("P1:0", "P1:1", "P1:2"):
            self.assertIn(cell, md)
        self.assertIn("提案なし", md)  # P1:2 の rule マーク

    def test_call_stats(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path)
        c = report["calls"]
        self.assertEqual(c["totalCalls"], 3)
        self.assertAlmostEqual(c["avgDurationMsPerCall"], 300.0)
        self.assertAlmostEqual(c["avgCostUsdPerCall"], 0.01)

    def test_breakdown_by_certainty(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path)
        self.assertIn("high", report["byCertainty"])
        self.assertIn("medium", report["byCertainty"])
        self.assertEqual(report["byCertainty"]["high"]["cells"], 2)

    def test_idx_filter(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path,
                                             idx_filter={0, 1})
        self.assertEqual(report["summary"]["cells"], 2)

    def test_markdown_renders_without_error(self):
        report = review_ai_eval.build_report(self.run_dir, "t1", self.truth_path)
        md = review_ai_eval.render_markdown(report)
        self.assertIn("AI レビュー採点結果", md)
        self.assertIn("|", md)

    def test_event_agreement_partial(self):
        truth = {"voices": {"1": [{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                                   "pitches": ["C4"]},
                                  {"onset": "1", "dur": "1", "type": "quarter", "dots": 0,
                                   "pitches": ["D4"]}]}}
        proposal = {"voices": {"1": [{"onset": "0", "dur": "1", "type": "quarter",
                                      "dots": 0, "pitches": ["C4"]},
                                     {"onset": "1", "dur": "1", "type": "quarter",
                                      "dots": 0, "pitches": ["E4"]}]}}
        ratio = review_ai_eval.event_agreement_ratio(truth, proposal)
        self.assertAlmostEqual(ratio, 0.5)

    def test_missing_truth_file_is_a_normal_error(self):
        with self.assertRaises((IOError, OSError)):
            review_ai_eval.load_truth(os.path.join(self.tmp, "does-not-exist.json"))

    def test_cli_writes_out_file_not_stdout_json(self):
        import io
        import contextlib

        out_path = os.path.join(self.tmp, "custom-eval.json")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = review_ai_eval.main(["--run", self.run_dir, "--tag", "t1",
                                      "--truth", self.truth_path, "--out", out_path])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(out_path))
        with io.open(out_path, encoding="utf-8") as f:
            written = json.load(f)
        self.assertIn("rows", written)
        self.assertEqual(len(written["rows"]), 3)

        printed = stdout.getvalue()
        # stdout は要約 + 1 行一覧だけで、詳細 JSON の丸ごとダンプ（"rows" キー等）は出さない。
        self.assertIn("AI レビュー採点結果", printed)
        self.assertIn("P1:1", printed)
        self.assertNotIn('"rows"', printed)
        self.assertNotIn('"attributes"', printed)

    def test_cli_default_out_path(self):
        import io
        import contextlib

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            review_ai_eval.main(["--run", self.run_dir, "--tag", "t1",
                                 "--truth", self.truth_path])
        default_path = os.path.join(self.run_dir, "phase2", "ai-runs", "t1", "eval.json")
        self.assertTrue(os.path.exists(default_path))


if __name__ == "__main__":
    unittest.main()
