#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/review/test_repitch.py -- review/repitch.py（音高の決定的な付け替え）。

Run via: python3 -m unittest discover -s tests/review -p "test_*.py"

構成:

* ``TestStaffPosition`` … 位置 <-> 音名・調号 -> alter の純関数（合成データのみ）
* ``TestReclefSynthetic`` … 手書きの MusicXML に対する ``reclef_cell`` の規則
* ``TestReclefRealData`` … ``output-run3-p1-4`` と ``review/.../truth/page-1.json``
  （どちらも無い環境がありうるので skip 可能）。P3:11 を C3 に直したときの
  「付け替えた音高が正解とどこまで一致するか」を実測する
* ``TestRepitchMarksIntegration`` … ``--repitch`` で作ったフェーズ1マークを
  一時ディレクトリで承認 -> apply -> freeze する結合テスト
"""

import io
import json
import os
import shutil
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

from review.repitch import (                                          # noqa: E402
    RepitchError, accidental_alter, diatonic_number, from_diatonic_number,
    key_alter_for, key_alter_table, parse_clef, pitch_to_position,
    position_to_pitch, reclef_cell,
)
from review.score import Score                                        # noqa: E402

MXL_PATH = os.path.join(_REPO_ROOT, "output-run3-p1-4", "korngold_quartet.musicxml")
TRUTH_PATH = os.path.join(_REPO_ROOT, "runs", "korngold_quartet", "p1-4",
                          "truth", "page-1.json")
HAS_REAL_DATA = os.path.exists(MXL_PATH) and os.path.exists(TRUTH_PATH)


# --------------------------------------------------------------------------- 純関数

class TestStaffPosition(unittest.TestCase):
    """位置 <-> 音名の相互変換。位置は「第 1 線 = 0、線と間で 1 ずつ」。"""

    ALL_CLEFS = ["G1", "G2", "F3", "F4", "F5", "C1", "C2", "C3", "C4", "C5"]

    def test_round_trip_for_every_clef(self):
        for clef in self.ALL_CLEFS:
            for pos in range(-12, 21):
                step, octave = position_to_pitch(pos, clef)
                self.assertEqual(pitch_to_position(step, octave, clef), pos,
                                 "%s pos=%d" % (clef, pos))

    def test_round_trip_pitch_side(self):
        for clef in self.ALL_CLEFS:
            for octave in range(0, 8):
                for step in "CDEFGAB":
                    pos = pitch_to_position(step, octave, clef)
                    self.assertEqual(position_to_pitch(pos, clef), (step, octave))

    def test_reference_lines(self):
        # 第 n 線の位置は 2*(n-1)
        self.assertEqual(position_to_pitch(2, "G2"), ("G", 4))    # ト音記号 第2線 = G4
        self.assertEqual(position_to_pitch(4, "C3"), ("C", 4))    # アルト記号 第3線 = C4
        self.assertEqual(position_to_pitch(6, "F4"), ("F", 3))    # ヘ音記号 第4線 = F3
        self.assertEqual(pitch_to_position("G", 4, "G2"), 2)
        self.assertEqual(pitch_to_position("C", 4, "C3"), 4)
        self.assertEqual(pitch_to_position("F", 3, "F4"), 6)
        # テノール記号・ソプラノ記号・メゾソプラノ記号・バリトン(F)記号・フレンチ記号
        self.assertEqual(position_to_pitch(6, "C4"), ("C", 4))
        self.assertEqual(position_to_pitch(0, "C1"), ("C", 4))
        self.assertEqual(position_to_pitch(2, "C2"), ("C", 4))
        self.assertEqual(position_to_pitch(4, "F3"), ("F", 3))
        self.assertEqual(position_to_pitch(0, "G1"), ("G", 4))

    def test_ledger_lines_above_and_below(self):
        # ト音記号: 五線の上下の加線
        self.assertEqual(position_to_pitch(10, "G2"), ("A", 5))    # 第1間上 = A5
        self.assertEqual(position_to_pitch(12, "G2"), ("C", 6))    # 上第1線 = C6
        self.assertEqual(position_to_pitch(-2, "G2"), ("C", 4))    # 下第1線 = C4
        self.assertEqual(position_to_pitch(-4, "G2"), ("A", 3))    # 下第2線 = A3
        # ヘ音記号: 下第1線 = E2、上第1線 = C4
        self.assertEqual(position_to_pitch(-2, "F4"), ("E", 2))
        self.assertEqual(position_to_pitch(10, "F4"), ("C", 4))

    def test_octave_boundary_b_to_c(self):
        # B4 -> C5 で octave が上がる（位置は 1 つ上）
        self.assertEqual(pitch_to_position("B", 4, "G2"), 4)
        self.assertEqual(pitch_to_position("C", 5, "G2"), 5)
        self.assertEqual(position_to_pitch(4, "G2"), ("B", 4))
        self.assertEqual(position_to_pitch(5, "G2"), ("C", 5))
        # 下に向かっても連続している（C4 の 1 つ下は B3）
        self.assertEqual(position_to_pitch(-2, "G2"), ("C", 4))
        self.assertEqual(position_to_pitch(-3, "G2"), ("B", 3))
        self.assertEqual(diatonic_number("B", 3) + 1, diatonic_number("C", 4))
        self.assertEqual(from_diatonic_number(diatonic_number("C", 4)), ("C", 4))

    def test_octave_change_clefs(self):
        # G2(-1)（テノール用のト音記号）は同じ位置が 1 オクターブ下
        self.assertEqual(position_to_pitch(2, "G2(-1)"), ("G", 3))
        self.assertEqual(pitch_to_position("G", 3, "G2(-1)"), 2)
        self.assertEqual(position_to_pitch(2, "G2(1)"), ("G", 5))
        self.assertEqual(parse_clef("G2(-1)"), ("G", 2, -1))
        self.assertEqual(parse_clef("F4"), ("F", 4, 0))

    def test_unsupported_clefs_raise(self):
        for bad in (None, "percussion", "TAB", "none", "G", "G9", "X2"):
            with self.assertRaises(RepitchError):
                parse_clef(bad)

    def test_key_alters(self):
        flat3 = key_alter_table(-3)
        self.assertEqual(flat3["B"], -1)
        self.assertEqual(flat3["E"], -1)
        self.assertEqual(flat3["A"], -1)
        for step in "CDFG":
            self.assertEqual(flat3[step], 0)
        sharp2 = key_alter_table(2)
        self.assertEqual(sharp2["F"], 1)
        self.assertEqual(sharp2["C"], 1)
        for step in "DEGAB":
            self.assertEqual(sharp2[step], 0)
        self.assertEqual(key_alter_for(-3, "B"), -1)
        self.assertEqual(key_alter_for(2, "F"), 1)
        self.assertEqual(key_alter_for(0, "B"), 0)
        self.assertEqual(key_alter_for(None, "B"), 0)

    def test_accidental_alter(self):
        self.assertEqual(accidental_alter("flat"), -1)
        self.assertEqual(accidental_alter("natural"), 0)
        self.assertEqual(accidental_alter("sharp"), 1)
        self.assertEqual(accidental_alter("flat-flat"), -2)
        self.assertEqual(accidental_alter("double-sharp"), 2)
        self.assertIsNone(accidental_alter(None))
        self.assertIsNone(accidental_alter("quarter-flat"))


# --------------------------------------------------------------------------- 合成データ

HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<score-partwise version="4.0"><part-list>'
    '<score-part id="P1"><part-name>Viola</part-name></score-part>'
    '</part-list><part id="P1">'
)
FOOTER = "</part></score-partwise>"


def _note(step, octave, alter=None, duration=4, ntype="quarter", accidental=None,
          voice="1", chord=False, rest=False, tie=None, extra=""):
    parts = ["<note>"]
    if chord:
        parts.append("<chord/>")
    if rest:
        parts.append("<rest/>")
    else:
        parts.append("<pitch><step>%s</step>" % step)
        if alter is not None:
            parts.append("<alter>%d</alter>" % alter)
        parts.append("<octave>%d</octave></pitch>" % octave)
    for kind in (tie or []):
        parts.append('<tie type="%s"/>' % kind)
    parts.append("<duration>%d</duration><voice>%s</voice><type>%s</type>"
                 % (duration, voice, ntype))
    if accidental:
        parts.append("<accidental>%s</accidental>" % accidental)
    for kind in (tie or []):
        parts.append('<notations><tied type="%s"/></notations>' % kind)
    parts.append(extra)
    parts.append("</note>")
    return "".join(parts)


def _attributes(divisions=4, key=None, time=None, clef=None):
    out = ["<attributes>"]
    if divisions is not None:
        out.append("<divisions>%d</divisions>" % divisions)
    if key is not None:
        out.append("<key><fifths>%d</fifths></key>" % key)
    if time is not None:
        beats, _, bt = time.partition("/")
        out.append("<time><beats>%s</beats><beat-type>%s</beat-type></time>" % (beats, bt))
    if clef is not None:
        sign, line = clef[0], clef[1]
        out.append("<clef><sign>%s</sign><line>%s</line></clef>" % (sign, line))
    out.append("</attributes>")
    return "".join(out)


def _score(*measures):
    body = "".join('<measure number="%d">%s</measure>' % (i + 1, m)
                   for i, m in enumerate(measures))
    return Score.from_string(HEADER + body + FOOTER)


def _pitches(content, voice="1"):
    return [ev["pitches"] for ev in content["voices"][voice]]


def _first_note_pos(measure):
    """小節の先頭から見て、最初の note/backup/forward の位置（＝先頭 attributes の範囲）。"""
    for i, child in enumerate(measure):
        if child.tag in ("note", "backup", "forward"):
            return i
    return len(measure)


class TestReclefSynthetic(unittest.TestCase):
    """合成データで規則ひとつずつ。"""

    def test_alto_read_as_treble_is_restored(self):
        """C3 で印刷された小節を G2 として読んでしまった XML を C3 に直す。

        アルト記号の C4 の位置（第 3 線）は、ト音記号では B4。したがって XML に
        B4 と書かれている音は、C3 で読み直すと C4 になる。
        """
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("B", 4, alter=-1)      # C3 なら C4
                    + _note("C", 5)                # C3 なら D4
                    + _note("D", 5, alter=-1, accidental="flat")   # C3 なら Eb4
                    + _note("A", 4, alter=-1))     # C3 なら Bb3（調号 -3）
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        self.assertTrue(out["changed"])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(_pitches(out["content"]),
                         [["C4"], ["D4"], ["Eb4"], ["Bb3"]])
        self.assertEqual(out["content"]["attributes"],
                         {"time": "4/4", "timeSymbol": None, "key": -3, "clef": "C3"})

    def test_whole_notes_shift_by_a_sixth(self):
        """Viola がト音記号に変わったのを見落とすと全音符が 6 度ずれる（逆向き）。"""
        sc = _score(_attributes(divisions=4, key=0, time="4/4", clef="C3")
                    + _note("C", 4, duration=16, ntype="whole"))
        out = reclef_cell(sc, "P1", 0, {"clef": "G2"})
        # アルト記号の C4（第 3 線）は、ト音記号では B4（6 度上に見える）
        self.assertEqual(_pitches(out["content"]), [["B4"]])

    def test_explicit_accidental_is_kept(self):
        """印刷された臨時記号は五線上の位置が変わっても同じ（alter をそのまま使う）。"""
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("D", 6, accidental="natural")   # C3 では E5、ナチュラル
                    + _note("F", 5, alter=1, accidental="sharp"))  # C3 では G4、シャープ
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        self.assertEqual(_pitches(out["content"]), [["E5"], ["G#4"]])

    def test_key_alter_is_recomputed_for_the_new_name(self):
        """調号由来の alter は「新しい音名」に対して決め直す。"""
        # 調号 -3（Bb Eb Ab）。G2 の A4（= alter なし扱いにはならない）ではなく
        # 位置を保って C3 で読むと B3 -> 調号で Bb3。
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("A", 4, alter=-1)      # -> B3 -> 調号で Bb3
                    + _note("G", 4))               # -> A3 -> 調号で Ab3
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        self.assertEqual(_pitches(out["content"]), [["Bb3"], ["Ab3"]])

    def test_key_signature_change_only(self):
        """音部記号が同じで調号だけ変わる場合（位置は動かないが alter が変わる）。"""
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("B", 4, alter=-1)
                    + _note("E", 5, alter=-1)
                    + _note("F", 5))
        out = reclef_cell(sc, "P1", 0, {"key": 0})
        self.assertEqual(_pitches(out["content"]), [["B4"], ["E5"], ["F5"]])
        out2 = reclef_cell(sc, "P1", 0, {"key": 2})
        self.assertEqual(_pitches(out2["content"]), [["B4"], ["E5"], ["F#5"]])

    def test_accidental_carries_within_the_measure_across_voices(self):
        """明示の臨時記号は、同じ小節内の同じ位置（声部をまたぐ）に引き継ぐ。"""
        sc = _score(
            _attributes(key=0, time="4/4", clef="G2")
            + _note("D", 6, alter=1, accidental="sharp", duration=4, voice="1")
            + _note("D", 6, alter=1, duration=4, voice="1")   # accidental 無し
            + "<backup><duration>8</duration></backup>"
            + _note("D", 6, alter=1, duration=4, voice="2")   # 別声部・同じ位置
            + _note("D", 5, duration=4, voice="2"))           # 別オクターブ = 引き継がない
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        # G2 の D6 = 位置 13 -> C3 では E5。E5 に # が付き、後続も E#5。
        self.assertEqual(_pitches(out["content"], "1"), [["E#5"], ["E#5"]])
        self.assertEqual(_pitches(out["content"], "2"), [["E#5"], ["E4"]])

    def test_mid_measure_clef_change_splits_the_measure(self):
        """小節途中の音部記号変更で、前半と後半が別の規則で読まれる。"""
        sc = _score(_attributes(divisions=4, key=0, time="4/4", clef="G2")
                    + _note("G", 4) + _note("A", 4)
                    + _attributes(divisions=None, clef="C3")
                    + _note("C", 4) + _note("D", 4))
        base = sc.cell_content("P1", 0)
        self.assertEqual([e["clef"] for e in base["midAttributes"]], ["C3"])
        # 小節頭を C3、途中を F4 に付け替える
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"},
                          [{"onset": "2", "clef": "F4"}])
        # 前半: G2 の G4(pos2)/A4(pos3) -> C3 では A3 / B3
        # 後半: C3 の C4(pos4)/D4(pos5) -> F4 では D3 / E3
        self.assertEqual(_pitches(out["content"]),
                         [["A3"], ["B3"], ["D3"], ["E3"]])
        self.assertEqual([e["clef"] for e in out["content"]["midAttributes"]], ["F4"])

    def test_mid_attributes_at_the_end_of_the_measure_changes_nothing(self):
        """小節末に置かれた音部記号（次の段の予告）は鳴る音に影響しない。"""
        sc = _score(_attributes(divisions=4, key=-3, time="4/4", clef="G2")
                    + _note("B", 4, alter=-1, duration=16, ntype="whole"))
        out = reclef_cell(sc, "P1", 0, None, [{"onset": "4", "clef": "C3"}])
        self.assertEqual(_pitches(out["content"]), [["Bb4"]])
        self.assertTrue(out["changed"])          # midAttributes は変わっている

    def test_time_only_change_leaves_voices_alone(self):
        """拍子だけの変更では voices をそのまま返す（規則 3）。"""
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("B", 4, alter=-1) + _note("C", 5))
        before = sc.cell_content("P1", 0)
        out = reclef_cell(sc, "P1", 0, {"time": "3/4", "timeSymbol": None})
        self.assertEqual(out["content"]["voices"], before["voices"])
        self.assertTrue(out["changed"])
        self.assertEqual(out["content"]["attributes"]["time"], "3/4")

    def test_no_change_at_all(self):
        sc = _score(_attributes(key=-3, time="4/4", clef="G2") + _note("B", 4, alter=-1))
        out = reclef_cell(sc, "P1", 0, {})
        self.assertFalse(out["changed"])
        self.assertEqual(out["content"], sc.cell_content("P1", 0))

    def test_rests_durations_ties_tuplets_are_untouched(self):
        sc = _score(_attributes(divisions=4, key=0, time="4/4", clef="G2")
                    + _note(None, None, rest=True, duration=4)
                    + _note("G", 4, duration=2, ntype="eighth",
                            extra="<dot/><time-modification><actual-notes>3"
                                  "</actual-notes><normal-notes>2</normal-notes>"
                                  "</time-modification>")
                    + _note("A", 4, duration=10, ntype="half", tie=["start"]))
        before = sc.cell_content("P1", 0)
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        got = out["content"]["voices"]["1"]
        for i, ev in enumerate(got):
            for key in ("onset", "dur", "type", "dots", "tuplet", "tupletNormal",
                        "grace", "measureRest", "hidden"):
                self.assertEqual(ev.get(key), before["voices"]["1"][i].get(key),
                                 "event %d key %s" % (i, key))
        self.assertEqual([ev["pitches"] for ev in got], [[], ["A3"], ["B3"]])
        # タイの種類は保たれ、キーだけ新しい音名になる
        self.assertEqual(got[2]["tie"], {"B3": "start"})

    def test_chord_is_converted_note_by_note(self):
        sc = _score(_attributes(key=-3, time="4/4", clef="G2")
                    + _note("B", 4, alter=-1)
                    + _note("D", 5, alter=-1, accidental="flat", chord=True))
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        self.assertEqual(_pitches(out["content"]), [["C4", "Eb4"]])

    def test_tie_stop_keeps_the_alter_of_its_start(self):
        """調号だけを変えたとき、前の小節からタイで入る音は起点の alter を保つ。"""
        sc = _score(
            _attributes(divisions=4, key=-3, time="4/4", clef="G2")
            + _note("B", 4, alter=-1, duration=16, ntype="whole", tie=["start"]),
            _note("B", 4, alter=-1, duration=8, ntype="half", tie=["stop"])
            + _note("B", 4, alter=-1, duration=8, ntype="half"),
        )
        out = reclef_cell(sc, "P1", 1, {"key": 0})
        # タイの終点は Bb4 のまま。同じ位置の後続音も引き継いで Bb4。
        self.assertEqual(_pitches(out["content"]), [["Bb4"], ["Bb4"]])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["content"]["voices"]["1"][0]["tie"], {"Bb4": "stop"})

    def test_tie_stop_mismatch_warns_when_the_clef_moves_the_note(self):
        """音部記号が変わってタイの起点と終点が食い違うときは警告する。"""
        sc = _score(
            _attributes(divisions=4, key=0, time="4/4", clef="G2")
            + _note("B", 4, duration=16, ntype="whole", tie=["start"]),
            _note("B", 4, duration=16, ntype="whole", tie=["stop"]),
        )
        out = reclef_cell(sc, "P1", 1, {"clef": "C3"})
        self.assertEqual(_pitches(out["content"]), [["C4"]])
        self.assertEqual(len(out["warnings"]), 1)
        self.assertIn("タイ", out["warnings"][0])

    def test_tie_inside_the_measure_is_not_treated_as_incoming(self):
        sc = _score(
            _attributes(divisions=4, key=0, time="4/4", clef="G2")
            + _note("B", 4, duration=8, ntype="half", tie=["start"])
            + _note("B", 4, duration=8, ntype="half", tie=["stop"]))
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        self.assertEqual(out["warnings"], [])
        self.assertEqual(_pitches(out["content"]), [["C4"], ["C4"]])

    def test_unsupported_clef_warns_and_keeps_pitches(self):
        sc = _score(_attributes(key=0, time="4/4", clef="G2") + _note("B", 4))
        out = reclef_cell(sc, "P1", 0, {"clef": "percussion"})
        self.assertEqual(_pitches(out["content"]), [["B4"]])
        self.assertTrue(out["warnings"])
        self.assertEqual(out["content"]["attributes"]["clef"], "percussion")

    def test_omitted_keys_keep_the_current_value(self):
        sc = _score(_attributes(key=-3, time="4/4", clef="G2") + _note("B", 4, alter=-1))
        out = reclef_cell(sc, "P1", 0, {"clef": "C3"})
        attrs = out["content"]["attributes"]
        self.assertEqual(attrs["key"], -3)
        self.assertEqual(attrs["time"], "4/4")
        self.assertEqual(attrs["clef"], "C3")

    def test_mid_attributes_none_keeps_and_empty_clears(self):
        sc = _score(_attributes(divisions=4, key=0, time="4/4", clef="G2")
                    + _note("G", 4) + _note("A", 4)
                    + _attributes(divisions=None, clef="C3")
                    + _note("C", 4) + _note("D", 4))
        keep = reclef_cell(sc, "P1", 0, {})
        self.assertEqual([e["clef"] for e in keep["content"]["midAttributes"]], ["C3"])
        self.assertFalse(keep["changed"])
        clear = reclef_cell(sc, "P1", 0, {}, [])
        self.assertEqual(clear["content"]["midAttributes"], [])
        # 途中の C3 が消えるので、後半の 2 音（C4/D4 = pos 4/5）は G2 で読み直される
        self.assertEqual(_pitches(clear["content"]),
                         [["G4"], ["A4"], ["B4"], ["C5"]])

    def test_octave_change_clef_round_trip(self):
        sc = _score(_attributes(key=0, time="4/4", clef="G2") + _note("G", 4))
        out = reclef_cell(sc, "P1", 0, {"clef": "G2(-1)"})
        self.assertEqual(_pitches(out["content"]), [["G3"]])


# --------------------------------------------------------------------------- 実データ

@unittest.skipUnless(HAS_REAL_DATA, "output-run3-p1-4 / truth/page-1.json がありません")
class TestReclefRealData(unittest.TestCase):
    """p.1 の Viola（P3）idx 10-12 と Cello（P4）idx 12。

    P3 idx 11 は「原本はアルト記号、Audiveris はト音記号のまま」というセル。
    五線位置を保った付け替えで正解の音高にどこまで届くかを実測する
    （届かない分 = Audiveris が五線位置そのものを読み違えている音）。
    """

    @classmethod
    def setUpClass(cls):
        cls.score = Score.load(MXL_PATH)
        with io.open(TRUTH_PATH, "r", encoding="utf-8") as f:
            cls.truth = json.load(f)["cells"]

    def _reclef(self, pid, idx):
        t = self.truth["%s:%d" % (pid, idx)]
        return reclef_cell(self.score, pid, idx, t["attributes"], t["midAttributes"])

    def test_p3_idx11_pitch_match_rate(self):
        out = self._reclef("P3", 11)
        got = out["content"]["voices"]
        want = self.truth["P3:11"]["voices"]
        self.assertEqual(out["warnings"], [])

        total = matched = 0
        mismatches = []
        for voice in sorted(set(got) | set(want)):
            g_events = got.get(voice) or []
            w_events = want.get(voice) or []
            for i in range(max(len(g_events), len(w_events))):
                g = (g_events[i]["pitches"] if i < len(g_events) else None)
                w = (w_events[i]["pitches"] if i < len(w_events) else None)
                onset = (g_events[i]["onset"] if i < len(g_events)
                         else w_events[i]["onset"])
                n = max(len(g or []), len(w or []))
                total += n
                for j in range(n):
                    gp = (g or [None] * n)[j] if g and j < len(g) else None
                    wp = (w or [None] * n)[j] if w and j < len(w) else None
                    if gp is not None and gp == wp:
                        matched += 1
                    else:
                        mismatches.append((voice, onset, gp, wp))
        self.assertGreater(total, 0)
        rate = float(matched) / total
        v1_total = sum(len(ev["pitches"]) for ev in want["1"])
        v1_bad = len([m for m in mismatches if m[0] == "1"])
        sys.stderr.write(
            "\n[repitch] P3:11 音高一致 %d/%d = %.1f%%"
            "（声部1だけなら %d/%d = %.1f%%。声部2は Audiveris が作った幽霊声部で"
            "正解に対応が無い）\n            不一致: %s\n"
            % (matched, total, 100.0 * rate,
               v1_total - v1_bad, v1_total,
               100.0 * (v1_total - v1_bad) / v1_total,
               ", ".join("v%s onset %s 付け替え=%s 正解=%s" % m for m in mismatches)))
        # 付け替え前（ト音記号のままの現出力）は 1 音も合わない
        base = self.score.cell_content("P3", 11)["voices"]
        base_matched = sum(
            1 for i, ev in enumerate(base["1"])
            for j, p in enumerate(ev["pitches"])
            if i < len(want["1"]) and j < len(want["1"][i]["pitches"])
            and p == want["1"][i]["pitches"][j])
        self.assertEqual(base_matched, 0)
        # 付け替え後は 2/3 以上が一致する（残りは五線位置そのものの読み違い）
        self.assertGreaterEqual(rate, 2.0 / 3.0)

    def test_p3_idx11_voice1_pitches(self):
        """声部 1 は 1 音を除いて正解と一致する（その 1 音は五線位置の読み違い）。"""
        out = self._reclef("P3", 11)
        got = [ev["pitches"] for ev in out["content"]["voices"]["1"]]
        want = [ev["pitches"] for ev in self.truth["P3:11"]["voices"]["1"]]
        self.assertEqual(len(got), len(want))
        diff = [(i, g, w) for i, (g, w) in enumerate(zip(got, want)) if g != w]
        self.assertEqual(len(diff), 1, diff)
        self.assertEqual(diff[0][1], ["E5"])     # 付け替え結果
        self.assertEqual(diff[0][2], ["F5"])     # 正解（Audiveris が 1 段下に読んだ）

    def test_mid_attributes_only_diffs_do_not_touch_voices(self):
        """P3 idx 10・12、P4 idx 12 は小節末の音部記号だけの差なので voices は不変。"""
        for pid, idx in (("P3", 10), ("P3", 12), ("P4", 12)):
            out = self._reclef(pid, idx)
            self.assertEqual(out["content"]["voices"],
                             self.score.cell_content(pid, idx)["voices"],
                             "%s:%d" % (pid, idx))
            self.assertTrue(out["changed"], "%s:%d" % (pid, idx))
            self.assertEqual(out["warnings"], [])


# --------------------------------------------------------------------------- 結合

@unittest.skipUnless(HAS_REAL_DATA, "output-run3-p1-4 / truth/page-1.json がありません")
class TestRepitchMarksIntegration(unittest.TestCase):
    """``--repitch`` -> 承認 -> apply -> freeze。"""

    @classmethod
    def setUpClass(cls):
        import review_truth_marks as truth_marks
        cls.truth_marks = truth_marks
        cls.score = Score.load(MXL_PATH)
        with io.open(TRUTH_PATH, "r", encoding="utf-8") as f:
            cls.truth_doc = json.load(f)
        cls.plain = truth_marks.build_truth_marks(
            cls.score, cls.truth_doc, idx_filter=set(range(0, 13)))
        cls.repitched = truth_marks.build_truth_marks(
            cls.score, cls.truth_doc, idx_filter=set(range(0, 13)), repitch=True)

    def test_default_is_unchanged(self):
        self.assertEqual(self.plain, self.truth_marks.build_truth_marks(
            self.score, self.truth_doc, idx_filter=set(range(0, 13)), repitch=False))

    def test_only_p3_idx11_gets_repitched(self):
        flagged = [m["id"] for m in self.repitched
                   if (m.get("evidence") or {}).get("repitch")]
        self.assertEqual(flagged, ["p1-0011-P3-t1"])
        mark = next(m for m in self.repitched if m["id"] == "p1-0011-P3-t1")
        self.assertEqual(mark["source"], "truth")
        self.assertIn(self.truth_marks.REPITCH_NOTE, mark["reason"])
        content = mark["proposal"]["measures"]["P3"][0]
        self.assertEqual(content["attributes"]["clef"], "C3")
        self.assertEqual([ev["pitches"] for ev in content["voices"]["1"]][:3],
                         [["C4", "Eb4"], ["D4"], []])

    def test_other_marks_are_identical_to_the_plain_ones(self):
        plain = dict((m["id"], m) for m in self.plain)
        for mark in self.repitched:
            if mark["id"] == "p1-0011-P3-t1":
                continue
            self.assertEqual(mark, plain[mark["id"]], mark["id"])

    def test_approve_apply_freeze(self):
        from review.apply import freeze

        run_dir = tempfile.mkdtemp(prefix="review-repitch-")
        try:
            os.makedirs(os.path.join(run_dir, "phase1"))
            with io.open(os.path.join(run_dir, "phase1", "marks.json"), "w",
                         encoding="utf-8") as f:
                f.write(json.dumps({"version": 1, "phase": "structure",
                                    "marks": self.repitched}, ensure_ascii=False))
            with io.open(os.path.join(run_dir, "phase1", "decisions.jsonl"), "w",
                         encoding="utf-8") as f:
                for m in self.repitched:
                    f.write(json.dumps({"ts": "2026-01-01T00:00:00Z",
                                        "mark": m["id"], "action": "approve"}) + "\n")
            with io.open(os.path.join(run_dir, "manifest.json"), "w",
                         encoding="utf-8") as f:
                f.write(json.dumps({
                    "source": {"musicxml": os.path.relpath(MXL_PATH, _REPO_ROOT)},
                    "parts": [{"id": p} for p in ("P1", "P2", "P3", "P4")]}))

            tree, report = freeze(run_dir)
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["stale"], [])
            self.assertEqual(report["conflicts"], [])
            self.assertIn("p1-0011-P3-t1", report["applied"])

            frozen = Score.load(os.path.join(run_dir, "phase2", "base.musicxml"))
            cell = frozen.cell_content("P3", 11)
            want = self.repitched_content()
            self.assertEqual(cell["attributes"]["clef"], "C3")
            self.assertEqual(cell["voices"], want["voices"])
            # 次の小節の頭で元の音部記号（G2）に戻っている。
            # 復元は m11 の末尾の midAttributes（原本にも印刷されている予告の
            # ト音記号）が担うので、m12 の先頭 <attributes> に <clef> は出ない
            # ——有効状態としては G2 に戻っている、というのが正しい姿（§6.5）。
            self.assertEqual([e["clef"] for e in cell["midAttributes"]], ["G2"])
            self.assertEqual(frozen.state_after("P3", 11)["clef"], "G2")
            self.assertEqual(frozen.state_at0("P3", 12)["clef"], "G2")
            self.assertEqual(frozen.cell_content("P3", 12)["attributes"]["clef"], "G2")
            m12 = frozen.measure("P3", 12)
            leading = [c for c in list(m12)[:_first_note_pos(m12)]
                       if c.tag == "attributes"]
            self.assertEqual([a.find("clef") for a in leading], [None])
            # 触っていないセルのハッシュは不変
            for pid, idx in (("P1", 0), ("P2", 3), ("P3", 5), ("P4", 9)):
                self.assertEqual(frozen.cell_hash(pid, idx),
                                 self.score.cell_hash(pid, idx), "%s:%d" % (pid, idx))
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def repitched_content(self):
        mark = next(m for m in self.repitched if m["id"] == "p1-0011-P3-t1")
        return mark["proposal"]["measures"]["P3"][0]

    def test_cli_repitch_flag(self):
        tmp = tempfile.mkdtemp(prefix="review-repitch-cli-")
        try:
            out_path = os.path.join(tmp, "marks.json")
            r = subprocess.run(
                [sys.executable, os.path.join(_BIN_DIR, "review_truth_marks.py"),
                 "--xml", MXL_PATH, "--truth", TRUTH_PATH, "--out", out_path,
                 "--idx", "0-12", "--repitch"],
                capture_output=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
            with io.open(out_path, "r", encoding="utf-8") as f:
                doc = json.load(f)
            self.assertEqual(len(doc["marks"]), 5)
            flagged = [m["id"] for m in doc["marks"]
                       if (m.get("evidence") or {}).get("repitch")]
            self.assertEqual(flagged, ["p1-0011-P3-t1"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
