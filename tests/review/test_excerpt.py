#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/excerpt.py のテスト（単独で描画できる抜粋 XML）。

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
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.apply import apply, freeze                                # noqa: E402
from review.excerpt import excerpt, standalone_measure                # noqa: E402
from review.score import Score                                       # noqa: E402

DATA = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
HAS_DATA = os.path.exists(DATA)
SKIP = "テストデータがありません: %s" % os.path.relpath(DATA, REPO)


def load_fixture(name):
    with io.open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


def prepare_marks(marks, base):
    """フィクスチャの ``baseHash``（値が null）を、適用先のベースから計算して埋める。"""
    score = base if isinstance(base, Score) else Score.load(base)
    out = []
    for mark in marks:
        mark = copy.deepcopy(mark)
        for key in mark.get("baseHash") or {}:
            pid, _, idx = key.partition(":")
            mark["baseHash"][key] = score.cell_hash(pid, int(idx))
        out.append(mark)
    return out


@unittest.skipUnless(HAS_DATA, SKIP)
class ExcerptTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sc = Score.load(DATA)

    def _parse(self, xml):
        root = ET.fromstring(xml.encode("utf-8"))
        self.assertEqual(root.tag, "score-partwise")
        return root

    def _assert_head_attributes(self, root, expect_clefs):
        for pe in root.findall("part"):
            first = pe.find("measure")
            attrs = first.find("attributes")
            self.assertIsNotNone(attrs, pe.get("id"))
            tags = [c.tag for c in attrs if c.tag in
                    ("divisions", "key", "time", "clef")]
            self.assertEqual(tags, ["divisions", "key", "time", "clef"],
                             pe.get("id"))
            self.assertTrue(attrs.findtext("divisions"))
            self.assertIsNotNone(attrs.find("key/fifths"))
            self.assertIsNotNone(attrs.find("time/beats"))
            self.assertEqual(attrs.findtext("clef/sign") + attrs.findtext("clef/line"),
                             expect_clefs[pe.get("id")])

    def test_system_excerpt_is_standalone(self):
        parts = self.sc.part_ids
        xml = excerpt(self.sc, parts, 5, 8)
        root = self._parse(xml)
        self.assertEqual([p.get("id") for p in root.findall("part")], parts)
        for pe in root.findall("part"):
            self.assertEqual(len(pe.findall("measure")), 4)
        self._assert_head_attributes(
            root, {"P1": "G2", "P2": "G2", "P3": "C3", "P4": "F4"})
        # 先頭小節の <time> は idx 5 の 3/4
        self.assertEqual(
            root.find("part/measure/attributes/time/beats").text, "3")
        # <part-list> がパートと対応している
        self.assertEqual([sp.get("id") for sp in root.findall("part-list/score-part")],
                         parts)

    def test_single_measure_excerpt(self):
        xml = excerpt(self.sc, ["P3"], 7, 7)
        root = self._parse(xml)
        self.assertEqual(len(root.findall("part/measure")), 1)
        self._assert_head_attributes(root, {"P3": "C3"})
        attrs = root.find("part/measure/attributes")
        self.assertEqual(attrs.find("time").get("symbol"), "common")
        self.assertEqual(attrs.findtext("key/fifths"), "-3")

    def test_standalone_measure_helper(self):
        xml = standalone_measure(self.sc, "P4", 8, clean=True, part_name="Vc")
        root = self._parse(xml)
        self.assertEqual(root.findtext("part-list/score-part/part-name"), "Vc")
        self._assert_head_attributes(root, {"P4": "F4"})

    def test_prints_are_always_dropped(self):
        self.assertIsNotNone(self.sc.measure("P1", 5).find("print"))
        root = self._parse(excerpt(self.sc, ["P1"], 5, 8))
        self.assertEqual(list(root.iter("print")), [])

    def test_clean_strips_lyrics_directions_and_layout(self):
        # idx 7 の P3 には Audiveris が付けた <lyric> がある
        self.assertIsNotNone(self.sc.measure("P3", 7).find("note/lyric"))
        raw = self._parse(excerpt(self.sc, ["P3"], 7, 8, clean=False))
        self.assertTrue(list(raw.iter("lyric")))
        clean = self._parse(excerpt(self.sc, ["P3"], 7, 8, clean=True))
        for tag in ("lyric", "harmony", "figured-bass", "direction"):
            self.assertEqual(list(clean.iter(tag)), [], tag)
        for node in clean.iter():
            for a in ("default-x", "default-y", "relative-x", "relative-y", "width"):
                self.assertNotIn(a, node.attrib)

    def test_part_names_as_list_and_dict(self):
        root = self._parse(excerpt(self.sc, ["P1", "P4"], 0, 0,
                                   part_names=["Vn1", "Vc"]))
        self.assertEqual([sp.findtext("part-name")
                          for sp in root.findall("part-list/score-part")],
                         ["Vn1", "Vc"])
        root = self._parse(excerpt(self.sc, ["P1", "P4"], 0, 0,
                                   part_names={"P4": "Cello"}))
        self.assertEqual([sp.findtext("part-name")
                          for sp in root.findall("part-list/score-part")],
                         ["Voice", "Cello"])

    def test_mid_measure_clef_survives(self):
        root = self._parse(excerpt(self.sc, ["P3"], 9, 10))
        clefs = [c.findtext("sign") + c.findtext("line")
                 for c in root.iter("clef")]
        self.assertEqual(clefs, ["C3", "G2"])

    def test_excerpt_from_a_tree(self):
        marks = prepare_marks(load_fixture("marks-phase2.json")["marks"], DATA)
        decisions = [{"mark": m["id"], "action": "approve"} for m in marks]
        tree, _ = apply(DATA, marks, decisions)
        root = self._parse(excerpt(tree, ["P3"], 7, 7))
        self.assertEqual(root.find("part/measure/attributes/time/beats").text, "3")
        self.assertEqual(len(root.findall("part/measure/note")), 14)

    def test_excerpt_of_a_clipped_range(self):
        last = self.sc.measure_count("P1") - 1
        root = self._parse(excerpt(self.sc, ["P1"], last, last + 5))
        self.assertEqual(len(root.findall("part/measure")), 1)


@unittest.skipUnless(HAS_DATA, SKIP)
class ExcerptFromPhase2BaseTest(unittest.TestCase):
    """受け入れ条件 7: フェーズ 2 のベースからも抜粋できること。"""

    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="review-excerpt-")
        os.makedirs(os.path.join(self.run_dir, "phase1"))
        os.makedirs(os.path.join(self.run_dir, "phase2"))
        marks = prepare_marks(load_fixture("marks-phase1.json")["marks"], DATA)
        with io.open(os.path.join(self.run_dir, "manifest.json"), "w",
                     encoding="utf-8") as f:
            json.dump({"source": {"musicxml": DATA}}, f)
        with io.open(os.path.join(self.run_dir, "phase1", "marks.json"), "w",
                     encoding="utf-8") as f:
            json.dump({"version": 1, "phase": "structure", "marks": marks}, f,
                      ensure_ascii=False)
        with io.open(os.path.join(self.run_dir, "phase1", "decisions.jsonl"), "w",
                     encoding="utf-8") as f:
            for m in marks:
                f.write(json.dumps({"mark": m["id"], "action": "approve"}) + "\n")

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def test_excerpt_of_the_frozen_base(self):
        freeze(self.run_dir)
        base = os.path.join(self.run_dir, "phase2", "base.musicxml")
        sc = Score.load(base)
        xml = excerpt(sc, sc.part_ids, 5, 8, clean=True,
                      part_names=["Vn1", "Vn2", "Va", "Vc"])
        root = ET.fromstring(xml.encode("utf-8"))
        self.assertEqual(len(root.findall("part")), 4)
        for pe in root.findall("part"):
            self.assertEqual(len(pe.findall("measure")), 4)
            attrs = pe.find("measure/attributes")
            self.assertEqual([c.tag for c in attrs
                              if c.tag in ("divisions", "key", "time", "clef")],
                             ["divisions", "key", "time", "clef"])
        # 先頭小節（idx 5）は 3/4、idx 7 も 3/4 で idx 8 で C(4/4) に戻る
        times = [m.find("attributes/time")
                 for m in root.find("part").findall("measure")]
        self.assertEqual(times[0].findtext("beats"), "3")
        self.assertEqual(times[1].findtext("beats"), "4")
        self.assertEqual(times[2].findtext("beats"), "3")
        self.assertIsNone(times[2].get("symbol"))
        self.assertEqual(times[3].findtext("beats"), "4")
        self.assertEqual(times[3].get("symbol"), "common")
        numbers = [m.get("number") for m in root.find("part").findall("measure")]
        self.assertEqual(numbers, ["5", "6", "7", "8"])


if __name__ == "__main__":
    unittest.main()
