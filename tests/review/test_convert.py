#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/convert.py のテスト（CellContent <-> <measure> と最小編集）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"
"""

import io
import json
import os
import sys
import unittest
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review.convert import (                                          # noqa: E402
    build_measure, build_replacement, edit_measure, required_divisions_factor,
    scale_part_divisions,
)
from review.score import (                                            # noqa: E402
    Score, canonical_measure_xml, initial_state, scan_measure, serialize_element,
)

DATA = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
HAS_DATA = os.path.exists(DATA)
SKIP = "テストデータがありません: %s" % os.path.relpath(DATA, REPO)


def content_of(measure, divisions):
    """組み立てた <measure> から CellContent を取り出す（往復テスト用）。"""
    state = initial_state()
    state["divisions"] = divisions
    rec = scan_measure(measure, state)
    return {
        "attributes": {"time": rec["at0"]["time"],
                       "timeSymbol": rec["at0"]["timeSymbol"],
                       "key": rec["at0"]["key"], "clef": rec["at0"]["clef"]},
        "midAttributes": rec["mid"],
        "voices": rec["voices"],
    }


def load_fixture(name):
    with io.open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


class BuildTest(unittest.TestCase):

    def _content(self, events, attrs=None, voice="1"):
        return {
            "attributes": attrs or {"time": "4/4", "timeSymbol": None,
                                    "key": -3, "clef": "G2"},
            "midAttributes": [],
            "voices": {voice: events},
        }

    def test_chord_and_tie(self):
        c = self._content([
            {"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["Eb3", "Bb3"], "tie": {"Eb3": "start", "Bb3": "stop+start"}},
        ])
        m = build_measure(c, 24)
        notes = m.findall("note")
        self.assertEqual(len(notes), 2)
        self.assertIsNone(notes[0].find("chord"))
        self.assertIsNotNone(notes[1].find("chord"))
        self.assertEqual([t.get("type") for t in notes[1].findall("tie")],
                         ["stop", "start"])
        self.assertEqual(
            [t.get("type") for t in notes[1].find("notations").findall("tied")],
            ["stop", "start"])
        self.assertEqual(notes[0].findtext("duration"), "12")

    def test_dots_and_tuplet(self):
        c = self._content([
            {"onset": "0", "dur": "3/4", "type": "eighth", "dots": 1,
             "pitches": ["C4"]},
            {"onset": "3/4", "dur": "1/3", "type": "eighth", "dots": 0,
             "pitches": ["D4"], "tuplet": "3:2"},
            {"onset": "13/12", "dur": "1/3", "type": "eighth", "dots": 0,
             "pitches": ["E4"], "tuplet": "3:2"},
            {"onset": "17/12", "dur": "1/3", "type": "eighth", "dots": 0,
             "pitches": ["F4"], "tuplet": "3:2"},
        ])
        m = build_measure(c, 24)
        notes = m.findall("note")
        self.assertEqual(len(notes[0].findall("dot")), 1)
        tm = notes[1].find("time-modification")
        self.assertEqual(tm.findtext("actual-notes"), "3")
        self.assertEqual(tm.findtext("normal-notes"), "2")
        brackets = [n.find("notations/tuplet") for n in notes[1:]]
        self.assertEqual(brackets[0].get("type"), "start")
        self.assertIsNone(brackets[1])
        self.assertEqual(brackets[2].get("type"), "stop")

    def test_two_voices_use_backup(self):
        c = {
            "attributes": {"time": "4/4", "timeSymbol": None, "key": 0,
                           "clef": "G2"},
            "midAttributes": [],
            "voices": {
                "1": [{"onset": "0", "dur": "4", "type": "whole", "dots": 0,
                       "pitches": ["C4"]}],
                "2": [{"onset": "0", "dur": "4", "type": "whole", "dots": 0,
                       "pitches": ["E4"]}],
            },
        }
        m = build_measure(c, 24)
        tags = [ch.tag for ch in m]
        self.assertEqual(tags, ["note", "backup", "note"])
        self.assertEqual(m.find("backup").findtext("duration"), "96")

    def test_rest_and_forward(self):
        c = self._content([
            {"onset": "1", "dur": "1", "type": "quarter", "dots": 0, "pitches": []},
        ])
        m = build_measure(c, 24)
        self.assertEqual([ch.tag for ch in m], ["forward", "note"])
        self.assertEqual(m.find("forward").findtext("duration"), "24")
        self.assertIsNotNone(m.find("note/rest"))

    def test_accidentals_from_key_and_measure_context(self):
        # Eb 長調（fifths=-3, B/E/A が♭）
        c = self._content([
            {"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["Bb3"]},                 # 調号どおり -> 臨時記号なし
            {"onset": "1/2", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["Gb4"]},                 # 調号外 -> flat
            {"onset": "1", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["A#3"]},                 # A♭ -> A♯
            {"onset": "3/2", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["A3"]},                  # 直前の A♯ を打ち消す natural
            {"onset": "2", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["A3"]},                  # もう有効なので付けない
            {"onset": "5/2", "dur": "1/2", "type": "eighth", "dots": 0,
             "pitches": ["A4"]},                  # 別オクターブは調号どおり -> natural
        ])
        accs = [n.findtext("accidental")
                for n in build_measure(c, 24).findall("note")]
        self.assertEqual(accs, [None, "flat", "sharp", "natural", None, "natural"])

    def test_with_attributes(self):
        c = self._content([{"onset": "0", "dur": "4", "type": "whole", "dots": 0,
                            "pitches": ["C4"]}],
                          attrs={"time": "4/4", "timeSymbol": "common",
                                 "key": -3, "clef": "C3"})
        m = build_measure(c, 24, number="7", with_attributes=True)
        attrs = m.find("attributes")
        self.assertEqual([ch.tag for ch in attrs],
                         ["divisions", "key", "time", "clef"])
        self.assertEqual(attrs.findtext("divisions"), "24")
        self.assertEqual(attrs.find("time").get("symbol"), "common")
        self.assertEqual(m.get("number"), "7")

    def test_measure_rest(self):
        c = self._content([{"onset": "0", "dur": "4", "type": None, "dots": 0,
                            "pitches": [], "measureRest": True}])
        m = build_measure(c, 24)
        rest = m.find("note/rest")
        self.assertEqual(rest.get("measure"), "yes")
        self.assertIsNone(m.find("note/type"))

    def test_grace(self):
        c = self._content([
            {"onset": "0", "dur": "0", "type": "16th", "dots": 0,
             "pitches": ["D4"], "grace": True},
            {"onset": "0", "dur": "4", "type": "whole", "dots": 0,
             "pitches": ["C4"]},
        ])
        m = build_measure(c, 24)
        notes = m.findall("note")
        self.assertIsNotNone(notes[0].find("grace"))
        self.assertIsNone(notes[0].find("duration"))


class DivisionsTest(unittest.TestCase):

    def test_required_factor(self):
        c = {"attributes": {}, "midAttributes": [],
             "voices": {"1": [{"onset": "0", "dur": "1/3", "type": "eighth",
                               "dots": 0, "pitches": ["C4"]}]}}
        self.assertEqual(required_divisions_factor([c], 24), 1)
        self.assertEqual(required_divisions_factor([c], 4), 3)
        self.assertEqual(required_divisions_factor([c], 2), 3)

    def test_scale_part(self):
        part = ET.fromstring(
            "<part id='P1'><measure number='1'>"
            "<attributes><divisions>4</divisions></attributes>"
            "<note><duration>4</duration></note>"
            "<backup><duration>4</duration></backup>"
            "<forward><duration>2</duration></forward>"
            "</measure></part>")
        scale_part_divisions(part, 3)
        self.assertEqual(part.findtext("measure/attributes/divisions"), "12")
        self.assertEqual(part.findtext("measure/note/duration"), "12")
        self.assertEqual(part.findtext("measure/backup/duration"), "12")
        self.assertEqual(part.findtext("measure/forward/duration"), "6")


@unittest.skipUnless(HAS_DATA, SKIP)
class RoundTripTest(unittest.TestCase):
    """受け入れ条件 1: 全セルで content -> build_measure -> content が一致。"""

    @classmethod
    def setUpClass(cls):
        cls.sc = Score.load(DATA)

    def test_round_trip_every_cell(self):
        bad = []
        total = 0
        for pid in self.sc.part_ids:
            for idx in range(self.sc.measure_count(pid)):
                total += 1
                content = self.sc.cell_content(pid, idx)
                divisions = self.sc.state_at0(pid, idx)["divisions"]
                built = build_measure(content, divisions, with_attributes=True)
                back = content_of(built, divisions)
                if json.dumps(content, sort_keys=True) != \
                        json.dumps(back, sort_keys=True):
                    bad.append("%s:%d" % (pid, idx))
        self.assertEqual(total, 260)
        self.assertEqual(bad, [])

    def test_edit_with_identical_content_is_a_noop(self):
        bad = []
        for pid in self.sc.part_ids:
            for idx in range(self.sc.measure_count(pid)):
                m = self.sc.measure(pid, idx)
                content = self.sc.cell_content(pid, idx)
                divisions = self.sc.state_at0(pid, idx)["divisions"]
                out, changes = edit_measure(m, content, divisions)
                if changes or serialize_element(out) != serialize_element(m):
                    bad.append("%s:%d" % (pid, idx))
        self.assertEqual(bad, [])


@unittest.skipUnless(HAS_DATA, SKIP)
class EditTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sc = Score.load(DATA)
        cls.marks = dict((m["id"], m)
                         for m in load_fixture("marks-phase2.json")["marks"])

    def _apply(self, mark_id):
        mark = self.marks[mark_id]
        pid = mark["scope"]["parts"][0]
        idx = mark["scope"]["from"]
        content = mark["proposal"]["measures"][pid][0]
        divisions = self.sc.state_at0(pid, idx)["divisions"]
        return edit_measure(self.sc.measure(pid, idx), content, divisions)

    def test_n2_inserts_one_note_and_keeps_beams_and_slurs(self):
        """小修正では変えていない音符の <notations> と <beam> が残る。"""
        before = self.sc.measure("P3", 6)
        out, changes = self._apply("p2-0006-P3-n2")
        kinds = [c["kind"] for c in changes]
        self.assertIn("insert", kinds)
        self.assertNotIn("rebuild", kinds)
        self.assertEqual(len(out.findall("note")), len(before.findall("note")) + 1)
        self.assertEqual(len(list(out.iter("slur"))),
                         len(list(before.iter("slur"))))
        self.assertEqual(len(list(out.iter("beam"))),
                         len(list(before.iter("beam"))))
        inserted = [c for c in changes if c["kind"] == "insert"][0]
        self.assertEqual(inserted["pitches"], ["G3"])
        self.assertEqual(inserted["onset"], "9/4")

    def test_n4_changes_only_the_last_chord(self):
        before = self.sc.measure("P2", 8)
        out, changes = self._apply("p2-0008-P2-n4")
        self.assertEqual([c["kind"] for c in changes], ["modify"])
        self.assertEqual(changes[0]["pitches"], ["F#4", "A4"])
        self.assertEqual(len(list(out.iter("slur"))), len(list(before.iter("slur"))))
        self.assertEqual(len(list(out.iter("beam"))), len(list(before.iter("beam"))))
        notes = out.findall("note")
        self.assertEqual(notes[-1].findtext("duration"), "12")
        self.assertEqual(notes[-1].findtext("type"), "eighth")

    def test_n5_rewrites_the_accidental(self):
        out, changes = self._apply("p2-0008-P3-n5")
        self.assertEqual([c["kind"] for c in changes], ["modify"])
        note = [n for n in out.findall("note") if n.find("chord") is None][-1]
        self.assertEqual(note.findtext("pitch/step"), "A")
        self.assertIsNone(note.find("pitch/alter"))
        self.assertEqual(note.findtext("accidental"), "natural")

    def test_n3_falls_back_to_rebuild(self):
        """大半が変わるときは作り直し（<print>/<barline>/<direction> は引き継ぐ）。"""
        out, changes = self._apply("p2-0007-P3-n3")
        self.assertEqual([c["kind"] for c in changes], ["rebuild"])
        content = self.marks["p2-0007-P3-n3"]["proposal"]["measures"]["P3"][0]
        back = content_of(out, 24)
        self.assertEqual(json.dumps(back["voices"], sort_keys=True),
                         json.dumps(content["voices"], sort_keys=True))
        self.assertEqual(out.get("number"), "7")

    def test_rebuild_carries_print_barline_direction(self):
        # idx 0 は <print> を持つ。全イベントを差し替えて作り直しを起こす。
        content = self.sc.cell_content("P1", 0)
        content["voices"] = {"1": [
            {"onset": "%d/4" % i, "dur": "1/4", "type": "16th", "dots": 0,
             "pitches": [p]}
            for i, p in enumerate(["C5", "D5", "E5", "F5", "G5", "A5"])]}
        out, changes = edit_measure(self.sc.measure("P1", 0), content, 24)
        self.assertEqual([c["kind"] for c in changes], ["rebuild"])
        self.assertIsNotNone(out.find("print"))
        self.assertEqual(len(out.findall("direction")),
                         len(self.sc.measure("P1", 0).findall("direction")))

    def test_build_replacement_splits_one_measure_into_two(self):
        mark = load_fixture("marks-split.json")["marks"][0]
        contents = mark["proposal"]["measures"]["P1"]
        news, changes = build_replacement([self.sc.measure("P1", 6)], contents, 24)
        self.assertEqual(len(news), 2)
        self.assertEqual(news[0].get("number"), "6")
        self.assertEqual(news[1].get("number"), "7")
        self.assertEqual(len(changes), 2)
        for m, c in zip(news, contents):
            self.assertEqual(json.dumps(content_of(m, 24)["voices"], sort_keys=True),
                             json.dumps(c["voices"], sort_keys=True))

    def test_canonical_xml_of_untouched_measure_is_unchanged(self):
        m = self.sc.measure("P1", 3)
        out, changes = edit_measure(m, self.sc.cell_content("P1", 3), 24)
        self.assertEqual(changes, [])
        self.assertEqual(canonical_measure_xml(out), canonical_measure_xml(m))


if __name__ == "__main__":
    unittest.main()
