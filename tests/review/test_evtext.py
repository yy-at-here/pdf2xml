#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/evtext.py のテスト（イベント列テキスト <-> CellContent、差分・分類）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review import evtext                                              # noqa: E402

DATA = os.path.join(REPO, "runs", "korngold_quartet", "p1-4", "cells.json")
HAS_DATA = os.path.exists(DATA)


class DurationTest(unittest.TestCase):

    def test_basic_types(self):
        self.assertEqual(evtext.duration_from_type("quarter"), 1)
        self.assertEqual(evtext.duration_from_type("eighth"), evtext.Fraction(1, 2))
        self.assertEqual(evtext.duration_from_type("16th"), evtext.Fraction(1, 4))
        self.assertEqual(evtext.duration_from_type("whole"), 4)

    def test_dots(self):
        self.assertEqual(evtext.duration_from_type("eighth", dots=1), evtext.Fraction(3, 4))
        self.assertEqual(evtext.duration_from_type("quarter", dots=2), evtext.Fraction(7, 4))

    def test_tuplet(self):
        # 3連符の8分音符 (3:2) は通常の8分の 2/3
        self.assertEqual(evtext.duration_from_type("eighth", tuplet="3:2"),
                         evtext.Fraction(1, 3))

    def test_unknown_type(self):
        self.assertIsNone(evtext.duration_from_type("crotchet"))


class LineFormatTest(unittest.TestCase):

    def test_format_and_parse_roundtrip(self):
        ev = {"onset": "3/2", "dur": "1/2", "type": "eighth", "dots": 0,
              "pitches": ["Eb3", "Bb3"], "tie": {"Eb3": "start", "Bb3": "stop+start"}}
        line = evtext.format_event("1", ev)
        self.assertEqual(line, "v1 @3/2 Eb3+Bb3 eighth tie(Eb3)=start,tie(Bb3)=stop+start")
        voice, ev2 = evtext.parse_event_line(line)
        self.assertEqual(voice, "1")
        self.assertEqual(ev2["pitches"], ["Eb3", "Bb3"])
        self.assertEqual(ev2["tie"], {"Eb3": "start", "Bb3": "stop+start"})
        self.assertEqual(ev2["dur"], "1/2")

    def test_uniform_tie(self):
        ev = {"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
              "pitches": ["Bb3"], "tie": {"Bb3": "start"}}
        line = evtext.format_event("1", ev)
        self.assertEqual(line, "v1 @0 Bb3 eighth tie=start")

    def test_rest(self):
        ev = {"onset": "0", "dur": "1", "type": "quarter", "dots": 0, "pitches": []}
        line = evtext.format_event("1", ev)
        self.assertEqual(line, "v1 @0 R quarter")
        voice, ev2 = evtext.parse_event_line(line)
        self.assertEqual(ev2["pitches"], [])

    def test_dots_roundtrip(self):
        ev = {"onset": "0", "dur": "3/4", "type": "eighth", "dots": 1, "pitches": ["C4"]}
        line = evtext.format_event("1", ev)
        self.assertIn("eighth.", line)
        _voice, ev2 = evtext.parse_event_line(line)
        self.assertEqual(ev2["dots"], 1)
        self.assertEqual(ev2["dur"], "3/4")

    def test_measure_rest_requires_dur(self):
        with self.assertRaises(evtext.EvTextError):
            evtext.parse_event_line("v1 @0 R measure-rest")
        voice, ev = evtext.parse_event_line("v1 @0 R measure-rest dur=3")
        self.assertTrue(ev["measureRest"])
        self.assertEqual(ev["dur"], "3")

    def test_bad_pitch(self):
        with self.assertRaises(evtext.EvTextError):
            evtext.parse_event_line("v1 @0 H4 quarter")

    def test_unknown_token(self):
        with self.assertRaises(evtext.EvTextError):
            evtext.parse_event_line("v1 @0 C4 quarter bogus")

    def test_grace_and_tuplet(self):
        voice, ev = evtext.parse_event_line("v1 @1 C4+E4 eighth 3:2 grace tupnorm=eighth")
        self.assertTrue(ev["grace"])
        self.assertEqual(ev["tuplet"], "3:2")
        self.assertEqual(ev["tupletNormal"], "eighth")


class ParseTextTest(unittest.TestCase):

    def test_multi_line_and_comments(self):
        text = "\n".join([
            "# comment",
            "v1 @0 Bb4 eighth",
            "",
            "v1 @1/2 C5 eighth",
        ])
        voices, errors = evtext.parse_events_text(text)
        self.assertEqual(errors, [])
        self.assertEqual(len(voices["1"]), 2)

    def test_errors_collected_with_line_numbers(self):
        text = "v1 @0 Bb4 eighth\nnotaline\nv1 @1/2 H9 quarter\n"
        voices, errors = evtext.parse_events_text(text)
        self.assertEqual(len(errors), 2)
        self.assertIn("行2", errors[0])
        self.assertIn("行3", errors[1])

    def test_validate_onset_gap(self):
        voices, _ = evtext.parse_events_text("v1 @0 C4 eighth\nv1 @1 D4 eighth\n")
        hard, warn = evtext.validate_voices(voices, "4/4")
        self.assertEqual(len(hard), 1)
        self.assertIn("onset", hard[0])

    def test_validate_fill_status_warning_only(self):
        voices, _ = evtext.parse_events_text("v1 @0 C4 half\n")
        hard, warn = evtext.validate_voices(voices, "4/4")
        self.assertEqual(hard, [])
        self.assertEqual(len(warn), 1)

    def test_validate_ok(self):
        voices, _ = evtext.parse_events_text("v1 @0 C4 quarter\nv1 @1 D4 quarter\n"
                                              "v1 @2 E4 quarter\nv1 @3 F4 quarter\n")
        hard, warn = evtext.validate_voices(voices, "4/4")
        self.assertEqual(hard, [])
        self.assertEqual(warn, [])


class DiffTest(unittest.TestCase):

    def _content(self, events, voice="1", time="4/4"):
        return {"attributes": {"time": time, "timeSymbol": None, "key": 0, "clef": "G2"},
               "midAttributes": [], "voices": {voice: events}}

    def test_no_diff(self):
        evs = [{"onset": "0", "dur": "1", "type": "quarter", "dots": 0, "pitches": ["C4"]}]
        a = self._content(evs)
        b = self._content([dict(evs[0])])
        self.assertTrue(evtext.cells_equal(a, b))
        self.assertEqual(evtext.diff_cell_content(a, b), {})

    def test_type_wording_ignored(self):
        # type の表記だけ違って dur は同じ -> 差分なし（鳴る音に関係しない）
        a_ev = {"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0, "pitches": ["C4"]}
        b_ev = {"onset": "0", "dur": "1/2", "type": "8th-ish", "dots": 0, "pitches": ["C4"]}
        a = self._content([a_ev])
        b = self._content([b_ev])
        self.assertTrue(evtext.cells_equal(a, b))

    def test_pitch_change(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["D4"]}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "pitch")

    def test_accidental_change(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C#4"]}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "accidental")

    def test_duration_change(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["C4"]}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "duration")

    def test_dot_change(self):
        a = self._content([{"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["C4"]},
                           {"onset": "1/2", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["D4"]}])
        b = self._content([{"onset": "0", "dur": "3/4", "type": "eighth", "dots": 1,
                            "pitches": ["C4"]},
                           {"onset": "3/4", "dur": "1/4", "type": "16th", "dots": 0,
                            "pitches": ["D4"]}])
        diff = evtext.diff_cell_content(a, b)
        self.assertIn(diff["1"][0]["category"], ("dot", "duration"))

    def test_tie_change(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"], "tie": {"C4": "start"}}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "tie")

    def test_tuplet_change(self):
        a = self._content([{"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1/3", "type": "eighth", "dots": 0,
                            "pitches": ["C4"], "tuplet": "3:2"}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "tuplet")

    def test_note_missing_and_extra(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        b = self._content([{"onset": "0", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["C4"]},
                           {"onset": "1/2", "dur": "1/2", "type": "eighth", "dots": 0,
                            "pitches": ["D4"]}])
        diff = evtext.diff_cell_content(a, b)
        cats = [c["category"] for c in diff["1"]]
        self.assertIn("note-missing", cats)

    def test_rest_change(self):
        a = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": []}])
        b = self._content([{"onset": "0", "dur": "1", "type": "quarter", "dots": 0,
                            "pitches": ["C4"]}])
        diff = evtext.diff_cell_content(a, b)
        self.assertEqual(diff["1"][0]["category"], "rest")

    @unittest.skipUnless(HAS_DATA, "テストデータがありません: %s" % DATA)
    def test_known_p4_idx8_duration_bug(self):
        import json
        with open(DATA, "r", encoding="utf-8") as f:
            cells = json.load(f)["cells"]
        content = cells["P4:8"]["content"]
        fixed = evtext.voices_to_content(
            content["attributes"], content["midAttributes"],
            {"1": [dict(e) for e in content["voices"]["1"]]})
        fixed["voices"]["1"][-1] = dict(fixed["voices"]["1"][-1])
        fixed["voices"]["1"][-1]["type"] = "eighth"
        fixed["voices"]["1"][-1]["dur"] = "1/2"
        diff = evtext.diff_cell_content(content, fixed)
        self.assertEqual(diff["1"][0]["category"], "duration")


if __name__ == "__main__":
    unittest.main()
