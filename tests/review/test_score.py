#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/score.py のテスト。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

テストデータ ``output-run3-p1-4/korngold_quartet.musicxml`` は git 管理外なので、
無ければそのテストは skip する。
"""

import io
import os
import sys
import unittest
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.score import (                                            # noqa: E402
    Score, canonical_measure_xml, clef_string, format_pitch, key_alters,
    measure_hash, parse_pitch, serialize_element, serialize_tree,
)

DATA = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
HAS_DATA = os.path.exists(DATA)
SKIP = "テストデータがありません: %s" % os.path.relpath(DATA, REPO)


class PitchTest(unittest.TestCase):

    def test_format(self):
        self.assertEqual(format_pitch("E", "-1", "3"), "Eb3")
        self.assertEqual(format_pitch("F", "1", 4), "F#4")
        self.assertEqual(format_pitch("C", None, 5), "C5")
        self.assertEqual(format_pitch("E", "-2", 3), "Ebb3")
        self.assertEqual(format_pitch("A", 2, 3), "A##3")

    def test_parse(self):
        self.assertEqual(parse_pitch("Eb3"), ("E", -1, 3))
        self.assertEqual(parse_pitch("F#4"), ("F", 1, 4))
        self.assertEqual(parse_pitch("C5"), ("C", 0, 5))
        self.assertEqual(parse_pitch("Ebb3"), ("E", -2, 3))
        self.assertRaises(ValueError, parse_pitch, "H4")

    def test_key_alters(self):
        self.assertEqual(key_alters(-3), {"B": -1, "E": -1, "A": -1})
        self.assertEqual(key_alters(2), {"F": 1, "C": 1})
        self.assertEqual(key_alters(0), {})

    def test_clef_string(self):
        el = ET.fromstring("<clef><sign>C</sign><line>3</line></clef>")
        self.assertEqual(clef_string(el), "C3")
        el = ET.fromstring(
            "<clef><sign>G</sign><line>2</line>"
            "<clef-octave-change>-1</clef-octave-change></clef>")
        self.assertEqual(clef_string(el), "G2(-1)")


class HashTest(unittest.TestCase):

    def _m(self, body):
        return ET.fromstring("<measure number='1'>%s</measure>" % body)

    def test_layout_only_changes_do_not_show(self):
        a = self._m('<note default-x="10"><pitch><step>C</step><octave>4</octave>'
                    '</pitch><duration>24</duration></note>')
        b = self._m('<note default-x="99" default-y="3"><pitch><step>C</step>'
                    '<octave>4</octave></pitch><duration>24</duration></note>')
        self.assertEqual(measure_hash(a), measure_hash(b))

    def test_print_element_and_width_do_not_show(self):
        a = self._m('<note><rest /><duration>24</duration></note>')
        b = ET.fromstring(
            "<measure number='1' width='300'><print new-system='yes' />"
            "<note><rest /><duration>24</duration></note></measure>")
        self.assertEqual(measure_hash(a), measure_hash(b))

    def test_indentation_does_not_show(self):
        a = self._m("<note><rest /><duration>24</duration></note>")
        b = ET.fromstring(
            "<measure number='1'>\n  <note>\n    <rest />\n"
            "    <duration>24</duration>\n  </note>\n</measure>")
        self.assertEqual(measure_hash(a), measure_hash(b))

    def test_attribute_order_does_not_show(self):
        a = ET.fromstring("<measure number='1' implicit='yes'><note /></measure>")
        b = ET.fromstring("<measure implicit='yes' number='1'><note /></measure>")
        self.assertEqual(measure_hash(a), measure_hash(b))

    def test_measure_number_does_not_show(self):
        """番号はラベルなのでハッシュに出ない（freeze の振り直しで期限切れにしない）。"""
        a = self._m("<note><rest /><duration>24</duration></note>")
        b = ET.fromstring("<measure number='42'><note><rest />"
                          "<duration>24</duration></note></measure>")
        c = ET.fromstring("<measure><note><rest />"
                          "<duration>24</duration></note></measure>")
        self.assertEqual(measure_hash(a), measure_hash(b))
        self.assertEqual(measure_hash(a), measure_hash(c))

    def test_implicit_still_shows(self):
        a = self._m("<note><rest /><duration>24</duration></note>")
        b = ET.fromstring("<measure number='1' implicit='yes'><note><rest />"
                          "<duration>24</duration></note></measure>")
        self.assertNotEqual(measure_hash(a), measure_hash(b))

    def test_descendant_number_attributes_still_show(self):
        a = self._m('<note><duration>24</duration>'
                    '<beam number="1">begin</beam></note>')
        b = self._m('<note><duration>24</duration>'
                    '<beam number="2">begin</beam></note>')
        self.assertNotEqual(measure_hash(a), measure_hash(b))

    def test_pitch_change_shows(self):
        a = self._m('<note><pitch><step>C</step><octave>4</octave></pitch>'
                    '<duration>24</duration></note>')
        b = self._m('<note><pitch><step>C</step><alter>1</alter>'
                    '<octave>4</octave></pitch><duration>24</duration></note>')
        self.assertNotEqual(measure_hash(a), measure_hash(b))

    def test_attributes_change_shows(self):
        a = self._m("<attributes><divisions>24</divisions></attributes>")
        b = self._m("<attributes><divisions>48</divisions></attributes>")
        self.assertNotEqual(measure_hash(a), measure_hash(b))

    def test_direction_change_shows(self):
        a = self._m("<direction><direction-type><dynamics><p /></dynamics>"
                    "</direction-type></direction>")
        b = self._m("<direction><direction-type><dynamics><f /></dynamics>"
                    "</direction-type></direction>")
        self.assertNotEqual(measure_hash(a), measure_hash(b))

    def test_canonical_xml_sorts_attributes_and_drops_the_number(self):
        el = ET.fromstring(
            "<measure number='1' implicit='yes' width='300'><note /></measure>")
        self.assertEqual(canonical_measure_xml(el),
                         '<measure implicit="yes"><note/></measure>')


@unittest.skipUnless(HAS_DATA, SKIP)
class ScoreTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sc = Score.load(DATA)

    def test_part_ids_and_names(self):
        self.assertEqual(self.sc.part_ids, ["P1", "P2", "P3", "P4"])
        for pid in self.sc.part_ids:
            self.assertTrue(self.sc.part_names[pid])

    def test_measure_count_is_equal_across_parts(self):
        counts = set(self.sc.measure_count(p) for p in self.sc.part_ids)
        self.assertEqual(len(counts), 1)
        self.assertEqual(counts.pop(), 65)

    def test_measure_returns_element(self):
        m = self.sc.measure("P1", 0)
        self.assertEqual(m.tag, "measure")
        self.assertEqual(m.get("number"), "0")
        self.assertEqual(m.get("implicit"), "yes")

    def test_cell_content_shape(self):
        c = self.sc.cell_content("P3", 7)
        self.assertEqual(sorted(c), ["attributes", "midAttributes", "voices"])
        self.assertEqual(c["attributes"], {
            "time": "4/4", "timeSymbol": "common", "key": -3, "clef": "C3"})
        evs = c["voices"]["1"]
        self.assertEqual(evs[0]["pitches"], [])            # 休符
        self.assertEqual(evs[0]["onset"], "0")
        self.assertEqual(evs[1]["pitches"], ["Bb3"])
        self.assertEqual(evs[1]["dur"], "1/2")
        self.assertEqual(evs[1]["type"], "eighth")
        self.assertEqual(evs[1]["tie"], {"Bb3": "start"})
        self.assertEqual(evs[2]["pitches"], ["Eb3", "Bb3"])
        self.assertEqual(evs[2]["tie"], {"Eb3": "start", "Bb3": "stop+start"})
        self.assertEqual(evs[2]["onset"], "3/2")

    def test_cell_content_tuplet(self):
        found = None
        for pid in self.sc.part_ids:
            for i in range(self.sc.measure_count(pid)):
                for evs in self.sc.cell_content(pid, i)["voices"].values():
                    for ev in evs:
                        if ev.get("tuplet"):
                            found = ev
                            break
        self.assertIsNotNone(found, "連符のあるセルが見つからない")
        self.assertEqual(found["tuplet"], "3:2")

    def test_fill_status(self):
        self.assertEqual(self.sc.fill_status("P2", 5),
                         {"status": "UNDERFULL", "expected": "3", "actual": "23/8"})
        self.assertEqual(self.sc.fill_status("P3", 6),
                         {"status": "UNDERFULL", "expected": "4", "actual": "15/4"})
        self.assertEqual(self.sc.fill_status("P2", 8),
                         {"status": "OVERFULL", "expected": "4", "actual": "9/2"})
        self.assertEqual(self.sc.fill_status("P3", 7),
                         {"status": "OK", "expected": "4", "actual": "4"})

    def test_fill_status_agrees_with_dump_mxl(self):
        """拍の過不足の判定が tools/dump_mxl.py と一致すること（意味論の正本）。"""
        tools_dir = os.path.join(REPO, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import dump_mxl
        for pid in self.sc.part_ids:
            part = self.sc.part_element(pid)
            state = {"divisions": None, "beats": None, "beat_type": None,
                     "symbol": None, "fifths": None, "clef_sign": None,
                     "clef_line": None}
            for idx, m in enumerate(part.findall("measure")):
                ref = dump_mxl.process_measure(m, idx, state)["measure_status"]
                got = self.sc.fill_status(pid, idx)["status"]
                if ref in ("NOEVENTS", "UNKNOWN"):
                    continue
                self.assertEqual(got, ref, "%s idx %d" % (pid, idx))

    def test_state_before_at0_after(self):
        self.assertEqual(self.sc.state_at0("P1", 0), {
            "divisions": 24, "key": -3, "time": "4/4",
            "timeSymbol": "common", "clef": "G2"})
        self.assertEqual(self.sc.state_at0("P1", 5)["time"], "3/4")
        self.assertEqual(self.sc.state_at0("P1", 6)["time"], "4/4")
        self.assertEqual(self.sc.state_at0("P1", 6)["timeSymbol"], "common")
        # idx 7 は <time> を持たないので直前から引き継ぐ
        self.assertEqual(self.sc.state_before("P1", 7)["time"], "4/4")
        self.assertEqual(self.sc.state_at0("P1", 7)["time"], "4/4")

    def test_mid_attributes(self):
        mid = self.sc.mid_attributes("P3", 9)
        self.assertEqual(len(mid), 1)
        self.assertEqual(mid[0]["clef"], "G2")
        self.assertEqual(self.sc.state_at0("P3", 9)["clef"], "C3")
        self.assertEqual(self.sc.state_after("P3", 9)["clef"], "G2")
        self.assertEqual(self.sc.state_before("P3", 10)["clef"], "G2")

    def test_cell_hash_is_stable_and_distinct(self):
        h = self.sc.cell_hash("P3", 7)
        self.assertEqual(len(h), 40)
        self.assertEqual(h, Score.load(DATA).cell_hash("P3", 7))
        self.assertNotEqual(h, self.sc.cell_hash("P3", 8))

    def test_layout_breaks(self):
        breaks = self.sc.layout_breaks()
        self.assertEqual(len(breaks), self.sc.measure_count("P1"))
        self.assertEqual(sorted(breaks[0]),
                         ["implicit", "newPage", "newSystem", "number", "width"])
        self.assertTrue(breaks[0]["implicit"])
        self.assertEqual(breaks[0]["number"], "0")
        self.assertGreaterEqual(sum(1 for b in breaks if b["newPage"]), 3)
        self.assertGreater(sum(1 for b in breaks if b["newSystem"]), 5)
        self.assertIsInstance(breaks[0]["width"], float)

    def test_serialize_is_byte_identical(self):
        with io.open(DATA, encoding="utf-8") as f:
            raw = f.read()
        self.assertEqual(serialize_tree(self.sc.tree, header=self.sc.header,
                                        tail=self.sc.tail), raw)

    def test_comments_survive(self):
        self.assertIn("<!--", serialize_element(self.sc.part_element("P1")))


if __name__ == "__main__":
    unittest.main()
