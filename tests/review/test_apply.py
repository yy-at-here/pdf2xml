#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/apply.py のテスト（適用エンジン・attributes の正規化・freeze）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"
"""

import copy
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

from review.apply import (                                            # noqa: E402
    ApplyError, apply, apply_run, fold_decisions, freeze, preview_mark, renumber_measures,
    resolve_source, same_normalized,
)
from review.score import Score, serialize_tree                        # noqa: E402

DATA = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
HAS_DATA = os.path.exists(DATA)
SKIP = "テストデータがありません: %s" % os.path.relpath(DATA, REPO)


def load_fixture(name):
    with io.open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


def prepare_marks(marks, base):
    """フィクスチャの ``baseHash``（値が null）を、適用先のベースから計算して埋める。

    ``base`` は Score か MusicXML のパス。フィクスチャに固定値を焼くと
    「生ベースに当てる」か「freeze 後のベースに当てる」かで値が変わるので、
    適用先から計算する（期限切れのテストだけ意図的に誤った値を入れる）。
    """
    score = base if isinstance(base, Score) else Score.load(base)
    out = []
    for mark in marks:
        mark = copy.deepcopy(mark)
        for key in mark.get("baseHash") or {}:
            pid, _, idx = key.partition(":")
            mark["baseHash"][key] = score.cell_hash(pid, int(idx))
        out.append(mark)
    return out


def approve(marks):
    return [{"ts": "2026-09-20T00:00:0%dZ" % (i % 10), "mark": m["id"],
             "action": "approve"} for i, m in enumerate(marks)]


class DecisionsTest(unittest.TestCase):

    def test_last_action_wins(self):
        log = [
            {"mark": "a", "action": "approve"},
            {"mark": "b", "action": "reject"},
            {"mark": "a", "action": "reset"},
            {"mark": "c", "action": "manual"},
            {"mark": "b", "action": "approve"},
        ]
        self.assertEqual(fold_decisions(log),
                         {"a": "pending", "b": "approved", "c": "manual"})

    def test_unknown_actions_and_empty(self):
        self.assertEqual(fold_decisions([]), {})
        self.assertEqual(fold_decisions(None), {})
        self.assertEqual(fold_decisions([{"mark": "a", "action": "???"}]), {})


@unittest.skipUnless(HAS_DATA, SKIP)
class ApplyTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.base = Score.load(DATA)
        with io.open(DATA, encoding="utf-8") as f:
            cls.raw = f.read()
        cls.phase1 = prepare_marks(
            load_fixture("marks-phase1.json")["marks"], cls.base)
        cls.phase2 = prepare_marks(
            load_fixture("marks-phase2.json")["marks"], cls.base)
        cls.split = prepare_marks(
            load_fixture("marks-split.json")["marks"], cls.base)

    def _by_id(self, mark_id):
        for m in self.phase1 + self.phase2 + self.split:
            if m["id"] == mark_id:
                return copy.deepcopy(m)
        raise KeyError(mark_id)

    def _changed_cells(self, score):
        out = []
        for pid in self.base.part_ids:
            if score.measure_count(pid) != self.base.measure_count(pid):
                out.append("%s:count" % pid)
                continue
            for i in range(self.base.measure_count(pid)):
                if self.base.cell_hash(pid, i) != score.cell_hash(pid, i):
                    out.append("%s:%d" % (pid, i))
        return out

    # -- 受け入れ条件 2 ---------------------------------------------------
    def test_zero_approvals_is_byte_identical(self):
        tree, report = apply(DATA, self.phase2, [])
        self.assertEqual(report["applied"], [])
        self.assertEqual(serialize_tree(tree), self.raw)
        self.assertTrue(same_normalized(DATA, tree))

    def test_rejected_marks_are_not_applied(self):
        decisions = [{"mark": m["id"], "action": "reject"} for m in self.phase2]
        tree, report = apply(DATA, self.phase2, decisions)
        self.assertEqual(report["applied"], [])
        self.assertEqual(serialize_tree(tree), self.raw)

    # -- 受け入れ条件 3（S1） ---------------------------------------------
    def test_s1_inserts_3_4_and_restores_common_4_4(self):
        marks = self.phase1
        tree, report = apply(DATA, marks, approve(marks))
        self.assertEqual(report["applied"], [marks[0]["id"]])
        self.assertEqual(report["errors"], [])
        sc = Score.from_tree(tree)
        for pid in sc.part_ids:
            self.assertEqual(sc.state_at0(pid, 7)["time"], "3/4")
            self.assertIsNone(sc.state_at0(pid, 7)["timeSymbol"])
            t7 = sc.measure(pid, 7).find("attributes/time")
            self.assertIsNotNone(t7, "%s idx7 に <time> が無い" % pid)
            self.assertEqual(t7.findtext("beats"), "3")
            # idx 8 で元の C(4/4) が復元される
            t8 = sc.measure(pid, 8).find("attributes/time")
            self.assertIsNotNone(t8, "%s idx8 に <time> が無い" % pid)
            self.assertEqual(t8.findtext("beats"), "4")
            self.assertEqual(t8.get("symbol"), "common")
            self.assertEqual(sc.state_at0(pid, 8)["time"], "4/4")
            self.assertEqual(sc.state_at0(pid, 8)["timeSymbol"], "common")
            # idx 9 以降は元どおり（2/4）
            self.assertEqual(sc.state_at0(pid, 9)["time"], "2/4")
        self.assertEqual(sorted(self._changed_cells(sc)),
                         ["P1:7", "P2:7", "P3:7", "P4:7"])

    # -- 受け入れ条件 3（N1-N6） ------------------------------------------
    def test_note_marks_make_the_cell_ok_and_touch_nothing_else(self):
        for mark in self.phase2:
            pid = mark["scope"]["parts"][0]
            idx = mark["scope"]["from"]
            tree, report = apply(DATA, [mark], approve([mark]))
            self.assertEqual(report["applied"], [mark["id"]], mark["id"])
            self.assertEqual(report["errors"], [], mark["id"])
            sc = Score.from_tree(tree)
            self.assertEqual(sc.fill_status(pid, idx)["status"], "OK",
                             "%s: %s idx %d" % (mark["id"], pid, idx))
            self.assertEqual(self._changed_cells(sc), ["%s:%d" % (pid, idx)],
                             mark["id"])

    def test_all_note_marks_together(self):
        marks = self.phase2
        tree, report = apply(DATA, marks, approve(marks))
        self.assertEqual(sorted(report["applied"]),
                         sorted(m["id"] for m in marks))
        self.assertEqual(report["errors"], [])
        sc = Score.from_tree(tree)
        self.assertEqual(sorted(self._changed_cells(sc)),
                         ["P2:5", "P2:8", "P3:6", "P3:7", "P3:8", "P4:8"])
        for pid, idx in (("P2", 5), ("P3", 6), ("P3", 7), ("P2", 8),
                         ("P3", 8), ("P4", 8)):
            self.assertEqual(sc.fill_status(pid, idx)["status"], "OK",
                             "%s idx %d" % (pid, idx))

    def test_n2_keeps_beams_and_notations(self):
        mark = self._by_id("p2-0006-P3-n2")
        tree, _ = apply(DATA, [mark], approve([mark]))
        sc = Score.from_tree(tree)
        before, after = self.base.measure("P3", 6), sc.measure("P3", 6)
        self.assertEqual(len(list(after.iter("beam"))), len(list(before.iter("beam"))))
        self.assertEqual(len(list(after.iter("slur"))), len(list(before.iter("slur"))))
        self.assertEqual(len(after.findall("note")),
                         len(before.findall("note")) + 1)

    def test_n4_keeps_beams_and_notations(self):
        mark = self._by_id("p2-0008-P2-n4")
        tree, _ = apply(DATA, [mark], approve([mark]))
        sc = Score.from_tree(tree)
        before, after = self.base.measure("P2", 8), sc.measure("P2", 8)
        self.assertEqual(len(list(after.iter("beam"))), len(list(before.iter("beam"))))
        self.assertEqual(len(list(after.iter("slur"))), len(list(before.iter("slur"))))

    # -- 受け入れ条件 4 ---------------------------------------------------
    def test_order_independent(self):
        marks = self.phase2
        a, _ = apply(DATA, marks, approve(marks))
        b, _ = apply(DATA, list(reversed(marks)), list(reversed(approve(marks))))
        self.assertEqual(serialize_tree(a), serialize_tree(b))

    def test_order_independent_with_structure_and_notes(self):
        marks = self.phase1 + self.phase2
        a, _ = apply(DATA, marks, approve(marks))
        b, _ = apply(DATA, list(reversed(marks)), list(reversed(approve(marks))))
        self.assertEqual(serialize_tree(a), serialize_tree(b))

    def test_undo_returns_to_the_base(self):
        marks = self.phase2
        decisions = approve(marks)
        decisions += [{"mark": m["id"], "action": "reset"} for m in marks]
        tree, report = apply(DATA, marks, decisions)
        self.assertEqual(report["applied"], [])
        self.assertEqual(serialize_tree(tree), self.raw)

    def test_undo_of_one_mark_only(self):
        marks = self.phase2
        decisions = approve(marks) + [{"mark": marks[0]["id"], "action": "reset"}]
        tree, report = apply(DATA, marks, decisions)
        self.assertNotIn(marks[0]["id"], report["applied"])
        self.assertEqual(len(report["applied"]), len(marks) - 1)

    # -- 受け入れ条件 5 ---------------------------------------------------
    def test_stale_base_hash_is_reported_and_not_applied(self):
        mark = self._by_id("p2-0008-P2-n4")
        mark["baseHash"] = {"P2:8": "0" * 40}
        tree, report = apply(DATA, [mark], approve([mark]))
        self.assertEqual(report["applied"], [])
        self.assertEqual(len(report["stale"]), 1)
        self.assertEqual(report["stale"][0]["mark"], mark["id"])
        self.assertEqual(report["stale"][0]["cells"][0]["cell"], "P2:8")
        self.assertEqual(report["stale"][0]["cells"][0]["actual"],
                         self.base.cell_hash("P2", 8))
        self.assertEqual(serialize_tree(tree), self.raw)

    def test_fixtures_do_not_bake_base_hashes(self):
        """フィクスチャは baseHash の値を固定で持たない（テストが埋める）。"""
        for name in ("marks-phase1.json", "marks-phase2.json", "marks-split.json"):
            for mark in load_fixture(name)["marks"]:
                self.assertTrue(mark["baseHash"], mark["id"])
                for key, value in mark["baseHash"].items():
                    self.assertIsNone(value, "%s %s" % (mark["id"], key))

    def test_overlapping_approvals_are_an_error(self):
        a = self._by_id("p2-0008-P3-n5")
        b = copy.deepcopy(a)
        b["id"] = "p2-0008-P3-n5b"
        marks = [a, b]
        tree, report = apply(DATA, marks, approve(marks))
        self.assertEqual(report["applied"], [])
        self.assertEqual(len(report["conflicts"]), 1)
        self.assertEqual(report["conflicts"][0]["cell"], "P3:8")
        self.assertEqual(sorted(report["conflicts"][0]["marks"]),
                         sorted([a["id"], b["id"]]))
        self.assertTrue(report["errors"])
        self.assertEqual(serialize_tree(tree), self.raw)

    def test_marks_without_a_proposal_are_skipped(self):
        mark = self._by_id("p2-0008-P3-n5")
        mark["proposal"] = None
        tree, report = apply(DATA, [mark], approve([mark]))
        self.assertEqual(report["applied"], [])
        self.assertEqual(report["skipped"],
                         [{"mark": mark["id"], "reason": "no-proposal"}])
        self.assertEqual(serialize_tree(tree), self.raw)

    # -- 受け入れ条件 6 ---------------------------------------------------
    def test_split_k2_keeps_parts_aligned_and_earlier_marks_in_place(self):
        marks = self.split + [self._by_id("p2-0005-P2-n1")]
        tree, report = apply(DATA, marks, approve(marks))
        self.assertEqual(sorted(report["applied"]),
                         sorted(m["id"] for m in marks))
        self.assertEqual(report["errors"], [])
        sc = Score.from_tree(tree)
        self.assertEqual(set(report["measureCounts"].values()), set([66]))
        # 手前の idx 5 のマークはずれずに効いている
        self.assertEqual(sc.fill_status("P2", 5)["status"], "OK")
        for pid in sc.part_ids:
            self.assertEqual(sc.state_at0(pid, 6)["time"], "2/4")
            self.assertEqual(sc.state_at0(pid, 7)["time"], "2/4")
            # 分割の次（元 idx 7）で C(4/4) が戻る
            self.assertEqual(sc.state_at0(pid, 8)["time"], "4/4")
            self.assertEqual(sc.state_at0(pid, 8)["timeSymbol"], "common")

    # -- 正規化まわり -----------------------------------------------------
    def test_normalization_leaves_untouched_cells_alone(self):
        marks = self.phase1
        tree, _ = apply(DATA, marks, approve(marks))
        out = serialize_tree(tree)
        # 変わるのは idx 7（提案）と idx 8（拍子の復元）まわりだけ
        self.assertNotEqual(out, self.raw)
        sc = Score.from_tree(tree)
        for pid in sc.part_ids:
            for idx in (0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 20, 64):
                self.assertEqual(sc.cell_hash(pid, idx),
                                 self.base.cell_hash(pid, idx),
                                 "%s idx %d" % (pid, idx))

    def test_divisions_are_scaled_when_needed(self):
        mark = self._by_id("p2-0008-P4-n6")
        content = mark["proposal"]["measures"]["P4"][0]
        # 24 分割では表せない音価（1/5 拍）に差し替える
        content["voices"]["1"] = [
            {"onset": "0", "dur": "1/5", "type": "16th", "dots": 0,
             "pitches": ["C2"]},
            {"onset": "1/5", "dur": "19/5", "type": "whole", "dots": 0,
             "pitches": ["C2"]},
        ]
        tree, report = apply(DATA, [mark], approve([mark]))
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["divisionsScaled"], {"P4": 5})
        sc = Score.from_tree(tree)
        self.assertEqual(sc.state_at0("P4", 8)["divisions"], 120)
        self.assertEqual(sc.state_at0("P1", 8)["divisions"], 24)
        self.assertEqual(sc.fill_status("P4", 8)["status"], "OK")
        # 他パートは触られていない
        for pid in ("P1", "P2", "P3"):
            for idx in (0, 8, 30):
                self.assertEqual(sc.cell_hash(pid, idx),
                                 self.base.cell_hash(pid, idx))

    def test_report_lists_the_changed_notes(self):
        mark = self._by_id("p2-0005-P2-n1")
        _, report = apply(DATA, [mark], approve([mark]))
        changes = report["changes"][mark["id"]]
        self.assertEqual([c["kind"] for c in changes], ["modify"] * 3)
        self.assertEqual([c["onset"] for c in changes], ["9/4", "5/2", "11/4"])
        self.assertEqual([c["pitches"] for c in changes],
                         [["Gb4"], ["Gb4"], ["F4"]])

    def test_preview_colors_the_changed_notes(self):
        mark = self._by_id("p2-0008-P2-n4")
        out = preview_mark(DATA, mark, clean=True, part_names=["Vn2"])
        self.assertIn("<score-partwise", out["before"])
        self.assertNotIn('color="#C2410C"', out["before"])
        self.assertIn('color="#C2410C"', out["after"])
        self.assertIn("<part-name>Vn2</part-name>", out["after"])

    def test_preview_of_mark_without_proposal_does_not_crash(self):
        # 提案の無いマーク（機械チェックのみ・structure-suspect）は apply に掛けず、
        # 落ちずに after=None・changes=[] を返す（M3、CLI 実装者から報告のあった
        # 不具合の修正）。
        mark = {
            "id": "p2-0007-P3-r1", "phase": "notes",
            "scope": {"parts": ["P3"], "from": 7, "to": 7},
            "baseHash": {"P3:7": self.base.cell_hash("P3", 7)},
            "source": "rule", "category": "structure-suspect", "confidence": 0.4,
            "reason": "machine check only", "evidence": {}, "proposal": None,
            "supersedes": None,
        }
        out = preview_mark(DATA, mark, clean=True, part_names=["Va"])
        self.assertIn("<score-partwise", out["before"])
        self.assertIsNone(out["after"])
        self.assertEqual(out["changes"], [])
        self.assertEqual(out["report"]["skipped"],
                         [{"mark": "p2-0007-P3-r1", "reason": "no-proposal"}])
        self.assertEqual(out["report"]["errors"], [])


def make_run(base_path):
    """一時ディレクトリにレビュー実行ディレクトリの骨組みを作る（仕様 §4.1）。"""
    run_dir = tempfile.mkdtemp(prefix="review-run-")
    os.makedirs(os.path.join(run_dir, "phase1"))
    os.makedirs(os.path.join(run_dir, "phase2"))
    with io.open(os.path.join(run_dir, "manifest.json"), "w",
                 encoding="utf-8") as f:
        json.dump({"source": {"musicxml": base_path},
                   "parts": [{"id": "P%d" % i,
                              "name": ["Violin 1", "Violin 2", "Viola", "Cello"][i - 1]}
                             for i in (1, 2, 3, 4)]}, f)
    return run_dir


def write_phase(run_dir, phase, marks, phase_name):
    """フェーズの marks.json と decisions.jsonl（全件承認）を書く。"""
    sub = os.path.join(run_dir, "phase%d" % phase)
    with io.open(os.path.join(sub, "marks.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "phase": phase_name, "marks": marks}, f,
                  ensure_ascii=False)
    with io.open(os.path.join(sub, "decisions.jsonl"), "w", encoding="utf-8") as f:
        for row in approve(marks):
            f.write(json.dumps(row) + "\n")


@unittest.skipUnless(HAS_DATA, SKIP)
class FreezeTest(unittest.TestCase):

    def setUp(self):
        self.run_dir = make_run(DATA)
        marks = prepare_marks(load_fixture("marks-phase1.json")["marks"], DATA)
        write_phase(self.run_dir, 1, marks, "structure")

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def test_freeze_writes_phase2_base_and_renumbers(self):
        tree, report = freeze(self.run_dir)
        out = os.path.join(self.run_dir, "phase2", "base.musicxml")
        self.assertTrue(os.path.exists(out))
        self.assertTrue(os.path.exists(
            os.path.join(self.run_dir, "corrected.musicxml")))
        self.assertEqual(report["applied"], ["p1-0007-stack-s1"])
        sc = Score.load(out)
        numbers = [m.get("number") for m in sc.measures("P1")]
        self.assertEqual(numbers[:5], ["0", "1", "2", "3", "4"])
        self.assertEqual(numbers[-1], str(len(numbers) - 1))
        for pid in sc.part_ids:
            self.assertEqual([m.get("number") for m in sc.measures(pid)], numbers)
            self.assertEqual(sc.state_at0(pid, 7)["time"], "3/4")
            self.assertEqual(sc.state_at0(pid, 8)["timeSymbol"], "common")

    def test_renumber_without_pickup_starts_at_1(self):
        sc = Score.load(DATA)
        del sc.measure("P1", 0).attrib["implicit"]
        renumber_measures(sc.root)
        self.assertEqual(sc.measure("P1", 0).get("number"), "1")
        self.assertEqual(sc.measure("P2", 0).get("number"), "0")


@unittest.skipUnless(HAS_DATA, SKIP)
class TwoPhaseTest(unittest.TestCase):
    """実運用どおりの 2 フェーズ通し。

    S1 承認 -> apply(phase1) -> freeze -> フェーズ 2 のベースから baseHash を計算して
    N1-N6 を承認 -> apply(phase2)。
    """

    @classmethod
    def setUpClass(cls):
        cls.base = Score.load(DATA)

    def setUp(self):
        self.run_dir = make_run(DATA)
        phase1 = prepare_marks(load_fixture("marks-phase1.json")["marks"], DATA)
        write_phase(self.run_dir, 1, phase1, "structure")

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def test_phase1_then_phase2(self):
        # --- フェーズ 1
        _, report1 = apply_run(self.run_dir, 1)
        self.assertEqual(report1["applied"], ["p1-0007-stack-s1"])
        self.assertEqual(report1["stale"], [])
        self.assertEqual(report1["errors"], [])
        _, freeze_report = freeze(self.run_dir)
        self.assertEqual(freeze_report["applied"], ["p1-0007-stack-s1"])

        phase2_base = os.path.join(self.run_dir, "phase2", "base.musicxml")
        frozen = Score.load(phase2_base)
        # フェーズ 1 が内容を変えたのは idx 7 の 4 セルだけ。
        # 小節番号は振り直されているが、それ以外のセルのハッシュは変わらない。
        changed = [(pid, i) for pid in self.base.part_ids
                   for i in range(self.base.measure_count(pid))
                   if self.base.cell_hash(pid, i) != frozen.cell_hash(pid, i)]
        self.assertEqual(changed, [(pid, 7) for pid in self.base.part_ids])

        # --- フェーズ 2（baseHash は freeze 後のベースから計算する）
        phase2 = prepare_marks(load_fixture("marks-phase2.json")["marks"],
                               phase2_base)
        write_phase(self.run_dir, 2, phase2, "notes")
        _, report2 = apply_run(self.run_dir, 2)

        self.assertEqual(report2["stale"], [], "期限切れが出てはいけない")
        self.assertEqual(report2["conflicts"], [])
        self.assertEqual(report2["errors"], [])
        self.assertEqual(report2["warnings"], [])
        self.assertEqual(sorted(report2["applied"]),
                         sorted(m["id"] for m in phase2))

        out = Score.load(os.path.join(self.run_dir, "corrected.musicxml"))
        cells = [("P2", 5), ("P3", 6), ("P3", 7), ("P2", 8), ("P3", 8), ("P4", 8)]
        for pid, idx in cells:
            self.assertEqual(out.fill_status(pid, idx)["status"], "OK",
                             "%s idx %d" % (pid, idx))
        # P3:7 は 3/4 のまま OK（フェーズ 1 の拍子が効いている）
        self.assertEqual(out.state_at0("P3", 7)["time"], "3/4")
        self.assertEqual(out.fill_status("P3", 7),
                         {"status": "OK", "expected": "3", "actual": "3"})
        # 触っていないセルは freeze 後のベースからハッシュが変わっていない
        touched = set(cells)
        for pid in out.part_ids:
            for idx in range(out.measure_count(pid)):
                if (pid, idx) in touched:
                    continue
                self.assertEqual(out.cell_hash(pid, idx),
                                 frozen.cell_hash(pid, idx),
                                 "%s idx %d" % (pid, idx))

    def test_phase2_marks_made_against_the_raw_base_go_stale_only_for_idx7(self):
        """フェーズ 1 で内容が変わったセルの提案だけが期限切れになる。"""
        freeze(self.run_dir)
        phase2_base = os.path.join(self.run_dir, "phase2", "base.musicxml")
        # 生ベースに対して作った（= freeze 前の）マークをそのまま使う
        stale_marks = prepare_marks(load_fixture("marks-phase2.json")["marks"], DATA)
        write_phase(self.run_dir, 2, stale_marks, "notes")
        _, report = apply_run(self.run_dir, 2)
        self.assertEqual([row["mark"] for row in report["stale"]],
                         ["p2-0007-P3-n3"])
        self.assertEqual(len(report["applied"]), 5)
        del phase2_base


class RenumberHashTest(unittest.TestCase):
    """小節番号の振り直しはハッシュを変えない（番号は内容ではなくラベル）。"""

    SYNTHETIC = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>A</part-name></score-part>'
        '<score-part id="P2"><part-name>B</part-name></score-part></part-list>'
        '<part id="P1">'
        '<measure number="0" implicit="yes">'
        '<attributes><divisions>4</divisions><key><fifths>0</fifths></key>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        '<note><rest /><duration>4</duration><voice>1</voice>'
        '<type>quarter</type></note></measure>'
        '<measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type>'
        '<beam number="1">begin</beam></note></measure>'
        '<measure number="1"><note><pitch><step>D</step><octave>4</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type></note></measure>'
        '<measure><note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type></note></measure>'
        '</part>'
        '<part id="P2">'
        '<measure number="0" implicit="yes">'
        '<attributes><divisions>4</divisions><key><fifths>0</fifths></key>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>F</sign><line>4</line></clef></attributes>'
        '<note><rest /><duration>4</duration><voice>1</voice>'
        '<type>quarter</type></note></measure>'
        '<measure number="7"><note><pitch><step>C</step><octave>3</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type></note></measure>'
        '<measure number="7"><note><pitch><step>D</step><octave>3</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type></note></measure>'
        '<measure number="99"><note><pitch><step>E</step><octave>3</octave></pitch>'
        '<duration>16</duration><voice>1</voice><type>whole</type></note></measure>'
        '</part></score-partwise>')

    def test_duplicate_and_missing_numbers_do_not_affect_hashes(self):
        before = Score.from_string(self.SYNTHETIC)
        hashes = dict(((pid, i), before.cell_hash(pid, i))
                      for pid in before.part_ids
                      for i in range(before.measure_count(pid)))
        after = Score.from_string(self.SYNTHETIC)
        renumber_measures(after.root)
        self.assertEqual([m.get("number") for m in after.measures("P1")],
                         ["0", "1", "2", "3"])
        self.assertEqual([m.get("number") for m in after.measures("P2")],
                         ["0", "1", "2", "3"])
        for key, want in hashes.items():
            self.assertEqual(after.cell_hash(key[0], key[1]), want, str(key))

    def test_implicit_still_changes_the_hash(self):
        a = Score.from_string(self.SYNTHETIC)
        b = Score.from_string(self.SYNTHETIC)
        del b.measure("P1", 0).attrib["implicit"]
        self.assertNotEqual(a.cell_hash("P1", 0), b.cell_hash("P1", 0))

    def test_descendant_number_attributes_still_count(self):
        a = Score.from_string(self.SYNTHETIC)
        b = Score.from_string(self.SYNTHETIC)
        b.measure("P1", 1).find("note/beam").set("number", "2")
        self.assertNotEqual(a.cell_hash("P1", 1), b.cell_hash("P1", 1))


@unittest.skipUnless(HAS_DATA, SKIP)
class RenumberRealScoreTest(unittest.TestCase):

    def test_renumbering_the_real_score_keeps_every_hash(self):
        before = Score.load(DATA)
        after = Score.load(DATA)
        # 番号を重複・欠番だらけにしてから振り直す（分割/結合の後に起きる状況）
        for pid in after.part_ids:
            for idx, m in enumerate(after.measures(pid)):
                if idx % 3 == 0:
                    del m.attrib["number"]
                else:
                    m.set("number", str(idx // 2))
        numbers_before = [m.get("number") for m in before.measures("P1")]
        self.assertNotEqual([m.get("number") for m in after.measures("P1")],
                            numbers_before)
        for pid in before.part_ids:
            for idx in range(before.measure_count(pid)):
                self.assertEqual(after.cell_hash(pid, idx),
                                 before.cell_hash(pid, idx),
                                 "番号を壊した直後: %s idx %d" % (pid, idx))
        renumber_measures(after.root)
        self.assertEqual([m.get("number") for m in after.measures("P1")],
                         numbers_before)
        for pid in before.part_ids:
            for idx in range(before.measure_count(pid)):
                self.assertEqual(after.cell_hash(pid, idx),
                                 before.cell_hash(pid, idx),
                                 "振り直した後: %s idx %d" % (pid, idx))


class ResolveSourceTest(unittest.TestCase):
    """manifest の source.* の解決（実行ディレクトリ基準 → リポジトリルート基準 → cwd）。
    実データ不要（一時ディレクトリとリポジトリの LICENSE だけを使う）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = os.path.join(self.tmp.name, "runs", "book", "run")
        os.makedirs(self.run_dir)
        self.xml = os.path.join(self.tmp.name, "output", "score.musicxml")
        os.makedirs(os.path.dirname(self.xml))
        with open(self.xml, "w") as f:
            f.write("<score-partwise/>")

    def _manifest(self, **source):
        return {"source": source}

    def test_run_dir_relative(self):
        m = self._manifest(musicxml="../../../output/score.musicxml",
                           omr="../../../output/score.musicxml")
        self.assertEqual(resolve_source(m, self.run_dir), os.path.normpath(self.xml))
        self.assertEqual(resolve_source(m, self.run_dir, "omr"), os.path.normpath(self.xml))

    def test_repo_root_relative_legacy(self):
        m = self._manifest(musicxml="LICENSE")
        self.assertEqual(resolve_source(m, self.run_dir),
                         os.path.normpath(os.path.join(REPO, "LICENSE")))

    def test_run_dir_wins_over_repo_root(self):
        local = os.path.join(self.run_dir, "LICENSE")
        with open(local, "w") as f:
            f.write("x")
        m = self._manifest(musicxml="LICENSE")
        self.assertEqual(resolve_source(m, self.run_dir), os.path.normpath(local))

    def test_absolute(self):
        self.assertEqual(resolve_source(self._manifest(musicxml=self.xml), self.run_dir), self.xml)

    def test_missing(self):
        with self.assertRaises(ApplyError):
            resolve_source(self._manifest(musicxml="nope/missing.musicxml"), self.run_dir)
        with self.assertRaises(ApplyError):
            resolve_source(self._manifest(), self.run_dir, "omr")


if __name__ == "__main__":
    unittest.main()
