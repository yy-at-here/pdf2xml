#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/report.py (review_export.py) のテスト。

合成の marks.json / decisions.jsonl から、期待どおりの集計・承認率・
manual-todo の一覧が作れることを確認する。実行: python3 -m unittest discover
-s tests/review -p "test_*.py"
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.apply import freeze                                       # noqa: E402
from review.report import (                                           # noqa: E402
    build_report, compute_manual_todo, render_manual_todo_markdown,
    render_report_markdown,
)
from review.score import Score                                        # noqa: E402

DATA = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
HAS_DATA = os.path.exists(DATA)
SKIP = "テストデータがありません: %s" % os.path.relpath(DATA, REPO)


def _mark(id_, part, idx, source, category, confidence, reason=None):
    return {
        "id": id_, "phase": "notes",
        "scope": {"parts": [part], "from": idx, "to": idx},
        "baseHash": {"%s:%d" % (part, idx): "deadbeef"},
        "source": source, "category": category, "confidence": confidence,
        "reason": reason or ("reason for %s" % id_),
        "evidence": {}, "proposal": None, "supersedes": None,
    }


@unittest.skipUnless(HAS_DATA, SKIP)
class ExportTest(unittest.TestCase):
    """合成データ: 8 マーク（承認2・拒否3・要手修正1・未決2）、うち AI 提案付き
    （ai/ai+rule/hint）5 件（承認1・拒否3・要手修正1）。manual-todo は
    「要手修正」「拒否×機械チェック未解決」「未決」の 3 バケツすべてを含む。
    """

    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="review-export-test-")
        self.addCleanup(shutil.rmtree, self.run_dir, ignore_errors=True)

        manifest = {
            "source": {"musicxml": DATA},
            "parts": [{"id": "P1", "name": "Violin 1"}, {"id": "P2", "name": "Violin 2"},
                     {"id": "P3", "name": "Viola"}, {"id": "P4", "name": "Cello"}],
            "systems": [
                {"sheet": 1, "system": 1, "idxFrom": 0, "idxTo": 4},
                {"sheet": 1, "system": 2, "idxFrom": 5, "idxTo": 8},
                {"sheet": 1, "system": 3, "idxFrom": 9, "idxTo": 12},
            ],
        }
        with io.open(os.path.join(self.run_dir, "manifest.json"), "w",
                     encoding="utf-8") as f:
            json.dump(manifest, f)

        # phase1 は空のまま freeze する（小節番号を振り直した phase2/base.musicxml
        # だけが欲しい。load_marks/load_decisions は無いファイルを [] として扱う）。
        freeze(self.run_dir)
        self.sc = Score.load(os.path.join(self.run_dir, "phase2", "base.musicxml"))

        self.marks = [
            _mark("p2-0009-P4-a1", "P4", 9, "ai+rule", "note-missing", 0.85),
            _mark("p2-0006-P2-a1", "P2", 6, "ai", "duration", 0.6),
            _mark("p2-0006-P2-r1", "P2", 6, "rule", "duration", 0.5),
            _mark("p2-0002-P1-a1", "P1", 2, "ai", "tie", 0.7),
            _mark("p2-0002-P3-r1", "P3", 2, "rule", "structure-suspect", 0.4),
            _mark("p2-0009-P1-h1", "P1", 9, "hint", "accidental", 0.9),
            _mark("p2-0007-P3-a1", "P3", 7, "ai", "pitch", 0.8),
            _mark("p2-0007-P3-r1", "P3", 7, "rule", "pitch", 0.5),
        ]
        with io.open(os.path.join(self.run_dir, "phase2", "marks.json"), "w",
                     encoding="utf-8") as f:
            json.dump({"version": 1, "phase": "notes", "marks": self.marks}, f,
                      ensure_ascii=False)

        decisions = [
            {"ts": "2026-09-20T00:00:01Z", "mark": "p2-0009-P4-a1",
             "action": "manual", "note": "要確認"},
            {"ts": "2026-09-20T00:00:02Z", "mark": "p2-0006-P2-a1",
             "action": "reject", "note": "スタッカートだった"},
            {"ts": "2026-09-20T00:00:03Z", "mark": "p2-0002-P1-a1",
             "action": "reject"},
            {"ts": "2026-09-20T00:00:04Z", "mark": "p2-0009-P1-h1",
             "action": "approve"},
            {"ts": "2026-09-20T00:00:05Z", "mark": "p2-0007-P3-a1",
             "action": "reject"},
            {"ts": "2026-09-20T00:00:06Z", "mark": "p2-0007-P3-r1",
             "action": "approve"},
            # p2-0006-P2-r1 と p2-0002-P3-r1 には決定を付けない（未決のまま）
        ]
        with io.open(os.path.join(self.run_dir, "phase2", "decisions.jsonl"), "w",
                     encoding="utf-8") as f:
            for d in decisions:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------ report.json

    def test_totals_and_approval_rate(self):
        report = build_report(self.run_dir)
        self.assertEqual(report["markCount"], 8)
        t = report["totals"]
        self.assertEqual((t["approved"], t["rejected"], t["manual"], t["pending"]),
                         (2, 3, 1, 2))
        self.assertAlmostEqual(report["approvalRate"], 2.0 / 6)

    def test_ai_proposed_approval_rate_is_separate(self):
        report = build_report(self.run_dir)
        ai = report["aiProposed"]
        # ai / ai+rule / hint = p2-0009-P4-a1, p2-0006-P2-a1, p2-0002-P1-a1,
        # p2-0009-P1-h1, p2-0007-P3-a1 (5 件)。rule 単独の 3 件は含まない。
        self.assertEqual(ai["count"], 5)
        self.assertEqual((ai["approved"], ai["rejected"], ai["manual"], ai["pending"]),
                         (1, 3, 1, 0))
        self.assertAlmostEqual(report["aiProposedApprovalRate"], 1.0 / 5)
        # 全体の承認率とは別の数値であること（rule 込みの方が高い）
        self.assertNotAlmostEqual(report["approvalRate"], report["aiProposedApprovalRate"])

    def test_by_source_and_category_breakdown(self):
        report = build_report(self.run_dir)
        self.assertEqual(report["bySource"]["rule"]["count"], 3)
        self.assertEqual(report["bySource"]["rule"]["approved"], 1)
        self.assertEqual(report["bySource"]["ai"]["count"], 3)
        self.assertEqual(report["bySource"]["ai+rule"]["count"], 1)
        self.assertEqual(report["bySource"]["hint"]["count"], 1)
        self.assertEqual(report["byCategory"]["duration"]["count"], 2)
        self.assertEqual(report["byCategory"]["pitch"]["count"], 2)
        self.assertEqual(report["byCategory"]["tie"]["count"], 1)
        # 語彙にあるが出現しないカテゴリも 0 件で載る（安定した順序で出す設計）
        self.assertEqual(report["byCategory"]["clef"]["count"], 0)

    def test_confidence_bands(self):
        report = build_report(self.run_dir)
        bands = report["byConfidenceBand"]
        self.assertEqual(bands["<0.5"]["count"], 1)       # 0.4
        self.assertEqual(bands["0.5-0.8"]["count"], 4)     # 0.6, 0.5, 0.7, 0.5
        self.assertEqual(bands[">=0.8"]["count"], 3)       # 0.85, 0.9, 0.8

    def test_notes_list_collects_decision_notes(self):
        report = build_report(self.run_dir)
        notes = report["notes"]
        self.assertEqual(len(notes), 2)
        self.assertEqual(sorted(n["note"] for n in notes),
                         ["スタッカートだった", "要確認"])
        for n in notes:
            self.assertEqual(n["phase"], 2)

    def test_report_markdown_renders_without_error(self):
        report = build_report(self.run_dir)
        md = render_report_markdown(report)
        self.assertIn("承認率", md)
        self.assertIn("AI 提案付きマーク", md)
        self.assertIn("スタッカートだった", md)

    # ------------------------------------------------------------ manual-todo.md

    def test_manual_todo_buckets_and_order(self):
        items = compute_manual_todo(self.run_dir)
        got = [(it["markId"], it["bucket"], it["idx"], it["part"]) for it in items]
        self.assertEqual(got, [
            ("p2-0002-P3-r1", "pending", 2, "P3"),
            ("p2-0006-P2-a1", "rejected-flagged", 6, "P2"),
            ("p2-0006-P2-r1", "pending", 6, "P2"),
            ("p2-0009-P4-a1", "manual", 9, "P4"),
        ])

    def test_rejected_without_rule_mark_is_excluded(self):
        # p2-0002-P1-a1 は拒否されたが、同じセルに rule マークが無いので
        # 「機械チェックでは依然おかしい」と判断できず、manual-todo には出ない。
        items = compute_manual_todo(self.run_dir)
        ids = [it["markId"] for it in items]
        self.assertNotIn("p2-0002-P1-a1", ids)

    def test_rejected_with_resolved_rule_mark_is_excluded(self):
        # p2-0007-P3-a1 は拒否されたが、同じセルの rule マーク (p2-0007-P3-r1) は
        # 承認済み（機械チェックの指摘は解消済み）なので manual-todo には出ない。
        items = compute_manual_todo(self.run_dir)
        ids = [it["markId"] for it in items]
        self.assertNotIn("p2-0007-P3-a1", ids)
        self.assertNotIn("p2-0007-P3-r1", ids)  # 承認済みなのでそもそも対象外

    def test_manual_todo_carries_note_and_measure_number(self):
        items = compute_manual_todo(self.run_dir)
        manual_item = next(it for it in items if it["markId"] == "p2-0009-P4-a1")
        self.assertEqual(manual_item["note"], "要確認")
        expected_number = self.sc.measure("P4", 9).get("number")
        self.assertEqual(manual_item["number"], expected_number)
        self.assertEqual(manual_item["page"], 1)
        self.assertEqual(manual_item["system"], 3)

    def test_manual_todo_page_and_system_ordering(self):
        items = compute_manual_todo(self.run_dir)
        # idx2 (system1) より idx6 (system2) が後、idx9 (system3) が最後
        systems_seen = [it["system"] for it in items]
        self.assertEqual(systems_seen, sorted(systems_seen))

    def test_manual_todo_markdown_renders_without_error(self):
        items = compute_manual_todo(self.run_dir)
        md = render_manual_todo_markdown(items, self.run_dir)
        self.assertIn("要手修正チェックリスト", md)
        self.assertIn("要確認", md)
        self.assertIn("idx 9", md)
        self.assertIn("Cello", md)

    def test_empty_run_renders_no_items_message(self):
        empty_dir = tempfile.mkdtemp(prefix="review-export-empty-")
        self.addCleanup(shutil.rmtree, empty_dir, ignore_errors=True)
        shutil.copy(os.path.join(self.run_dir, "manifest.json"),
                   os.path.join(empty_dir, "manifest.json"))
        os.makedirs(os.path.join(empty_dir, "phase2"))
        shutil.copy(os.path.join(self.run_dir, "phase2", "base.musicxml"),
                   os.path.join(empty_dir, "phase2", "base.musicxml"))
        items = compute_manual_todo(empty_dir)
        self.assertEqual(items, [])
        md = render_manual_todo_markdown(items, empty_dir)
        self.assertIn("残っている項目はありません", md)


if __name__ == "__main__":
    unittest.main()
