#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/convert.py -- CellContent（イベント列）と ``<measure>`` の相互変換。

Python 3.8 / stdlib のみ。

* :func:`build_measure` -- CellContent から ``<measure>`` を組み立てる（作り直し）。
* :func:`edit_measure`  -- 既存の ``<measure>`` を、提案のイベント列に合わせて
  **最小限の編集**で書き換える。変わらない音符のスラー・アーティキュレーション・
  強弱・連桁はそのまま残る。突き合わせが成立しないときは作り直して
  ``<direction>`` ``<print>`` ``<barline>`` を引き継ぐ。
* :func:`required_divisions_factor` / :func:`scale_part_divisions` --
  提案の音価が現在の divisions で整数にならないときの倍率計算と、パート全体の掛け直し。

使い方::

    from review.convert import build_measure, edit_measure
    m = build_measure(content, divisions=24, number='7')
    m2, changes = edit_measure(old_measure, content, divisions=24)
"""

import copy
import xml.etree.ElementTree as ET
from fractions import Fraction

from .score import (
    ALTER_TO_ACC, ATTRIBUTES_ORDER, clef_element, initial_state, key_alters,
    key_element, parse_frac, parse_pitch, scan_measure, state_element,
    time_element, voice_sort_key,
)

#: 提案で変更・追加した音符に付ける色（UI の色付け。仕様 §7）
CHANGE_COLOR = "#C2410C"

#: <note> の子要素の並び（MusicXML の規定順の抜粋）
NOTE_ORDER = (
    "grace", "cue", "chord", "pitch", "unpitched", "rest", "duration", "tie",
    "voice", "type", "dot", "accidental", "time-modification", "stem", "notehead",
    "notehead-text", "staff", "beam", "notations", "lyric", "play", "listen",
)
_NOTE_POS = dict((t, i) for i, t in enumerate(NOTE_ORDER))

#: edit_measure の突き合わせコスト（低いほど「同じ音符」とみなす）
COST_EQUAL = 0
COST_SHIFT = 1        # 音高も音価も同じで onset だけ違う
COST_SAME_PITCH = 2   # 音高が同じ（音価・タイなどが違う）
COST_SAME_ONSET_DUR = 3
COST_SAME_ONSET = 4
COST_OTHER = 6
COST_INSERT = 4
COST_DELETE = 4

#: 「同じ音符」とみなす上限コスト（rebuild 判定に使う）
KEEP_COST = COST_SAME_PITCH


class ConversionError(Exception):
    pass


class DivisionsError(ConversionError):
    """提案の音価が現在の divisions で整数にならない。``factor`` 倍すれば表せる。"""

    def __init__(self, factor):
        ConversionError.__init__(
            self, "durations need divisions x%d" % factor)
        self.factor = factor


# --------------------------------------------------------------------------- 補助

def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def _lcm(a, b):
    return a * b // _gcd(a, b) if a and b else (a or b)


def _ticks(frac, divisions):
    v = parse_frac(frac) * divisions
    if v.denominator != 1:
        raise DivisionsError(v.denominator)
    return int(v)


def required_divisions_factor(contents, divisions):
    """CellContent 群を ``divisions`` で表すのに必要な整数倍率を返す（1 なら不要）。"""
    factor = 1
    for content in contents:
        for evs in (content.get("voices") or {}).values():
            for ev in evs:
                for key in ("onset", "dur"):
                    if ev.get(key) is None:
                        continue
                    v = parse_frac(ev[key]) * divisions
                    factor = _lcm(factor, v.denominator)
        for entry in content.get("midAttributes") or []:
            if entry.get("onset") is not None:
                v = parse_frac(entry["onset"]) * divisions
                factor = _lcm(factor, v.denominator)
    return factor


def scale_part_divisions(part_el, factor):
    """パート内の ``<divisions>`` と全 ``<duration>`` を ``factor`` 倍する。"""
    if factor == 1:
        return
    for m in part_el.findall("measure"):
        for attrs in m.iter("attributes"):
            d = attrs.find("divisions")
            if d is not None and d.text:
                d.text = str(int(d.text) * factor)
        for child in m:
            if child.tag in ("note", "backup", "forward"):
                d = child.find("duration")
                if d is not None and d.text:
                    d.text = str(int(d.text) * factor)


def _insert_ordered(parent, child, order_map):
    pos = order_map.get(child.tag, len(order_map))
    idx = len(parent)
    for i, existing in enumerate(parent):
        if order_map.get(existing.tag, len(order_map)) > pos:
            idx = i
            break
    parent.insert(idx, child)
    return child


# --------------------------------------------------------------------------- 臨時記号

def accidental_plan(content):
    """CellContent 全体を走査して、どの音符に ``<accidental>`` を付けるか決める。

    調号と「小節内で既に出た臨時記号」を持ち回り、(step, octave) 単位で
    今有効な alter と違う音にだけ付ける（同じ和音内の同音は先頭だけ）。
    返り値は ``{(id(event), pitch_index): 'flat' or None}``。
    """
    fifths = (content.get("attributes") or {}).get("key")
    base = key_alters(fifths)
    explicit = {}
    plan = {}
    items = []
    for voice, evs in (content.get("voices") or {}).items():
        for ev in evs:
            items.append((parse_frac(ev["onset"]), voice_sort_key(voice), ev))
    items.sort(key=lambda t: (t[0], t[1]))
    for _, _, ev in items:
        for i, name in enumerate(ev.get("pitches") or []):
            try:
                step, alter, octave = parse_pitch(name)
            except ValueError:
                plan[(id(ev), i)] = None
                continue
            cur = explicit.get((step, octave), base.get(step, 0))
            if alter != cur:
                plan[(id(ev), i)] = ALTER_TO_ACC.get(alter)
                explicit[(step, octave)] = alter
            else:
                plan[(id(ev), i)] = None
    return plan


# --------------------------------------------------------------------------- 音符の組み立て

def _set_pitch(note, name):
    """``<note>`` の音高（または休符）を設定する。"""
    for tag in ("pitch", "rest", "unpitched"):
        el = note.find(tag)
        if el is not None:
            note.remove(el)
    if name is None:
        _insert_ordered(note, ET.Element("rest"), _NOTE_POS)
        return
    step, alter, octave = parse_pitch(name)
    p = ET.Element("pitch")
    ET.SubElement(p, "step").text = step
    if alter:
        ET.SubElement(p, "alter").text = str(alter)
    ET.SubElement(p, "octave").text = str(octave)
    _insert_ordered(note, p, _NOTE_POS)


def _set_accidental(note, acc):
    el = note.find("accidental")
    if acc is None:
        if el is not None:
            note.remove(el)
        return
    if el is None:
        el = _insert_ordered(note, ET.Element("accidental"), _NOTE_POS)
    el.text = acc


def _set_duration(note, ticks, ntype, dots):
    d = note.find("duration")
    if ticks is None:
        if d is not None:
            note.remove(d)
    else:
        if d is None:
            d = _insert_ordered(note, ET.Element("duration"), _NOTE_POS)
        d.text = str(ticks)
    t = note.find("type")
    if ntype is None:
        if t is not None:
            note.remove(t)
    else:
        if t is None:
            t = _insert_ordered(note, ET.Element("type"), _NOTE_POS)
        t.text = ntype
    have = note.findall("dot")
    for extra in have[dots:]:
        note.remove(extra)
    for _ in range(dots - len(have)):
        _insert_ordered(note, ET.Element("dot"), _NOTE_POS)


def _set_ties(note, kind):
    """``kind`` は None / 'start' / 'stop' / 'stop+start'。"""
    for el in note.findall("tie"):
        note.remove(el)
    notations = note.find("notations")
    if notations is not None:
        for el in notations.findall("tied"):
            notations.remove(el)
    kinds = [k for k in (kind or "").split("+") if k]
    kinds.sort(key=lambda k: 0 if k == "stop" else 1)
    for k in kinds:
        el = ET.Element("tie")
        el.set("type", k)
        _insert_ordered(note, el, _NOTE_POS)
    if kinds:
        if notations is None:
            notations = _insert_ordered(note, ET.Element("notations"), _NOTE_POS)
        for k in kinds:
            el = ET.Element("tied")
            el.set("type", k)
            notations.insert(0 if k == "stop" else len(notations), el)
    elif notations is not None and len(notations) == 0:
        note.remove(notations)


def _set_time_modification(note, tuplet, normal_type):
    el = note.find("time-modification")
    if not tuplet:
        if el is not None:
            note.remove(el)
        return
    actual, _, normal = str(tuplet).partition(":")
    if el is None:
        el = _insert_ordered(note, ET.Element("time-modification"), _NOTE_POS)
    for c in list(el):
        el.remove(c)
    ET.SubElement(el, "actual-notes").text = actual.strip()
    ET.SubElement(el, "normal-notes").text = normal.strip()
    if normal_type:
        ET.SubElement(el, "normal-type").text = normal_type


def _set_tuplet_bracket(note, kind, number="1"):
    notations = note.find("notations")
    if notations is not None:
        for el in notations.findall("tuplet"):
            notations.remove(el)
    if not kind:
        if notations is not None and len(notations) == 0:
            note.remove(notations)
        return
    if notations is None:
        notations = _insert_ordered(note, ET.Element("notations"), _NOTE_POS)
    el = ET.SubElement(notations, "tuplet")
    el.set("type", kind)
    el.set("number", number)


def _build_note(event, index, divisions, voice, plan, chord=False, bracket=None):
    note = ET.Element("note")
    if event.get("hidden"):
        note.set("print-object", "no")
    if event.get("grace"):
        _insert_ordered(note, ET.Element("grace"), _NOTE_POS)
    if chord:
        _insert_ordered(note, ET.Element("chord"), _NOTE_POS)
    pitches = event.get("pitches") or []
    name = pitches[index] if index < len(pitches) else None
    if name is None:
        rest = ET.Element("rest")
        if event.get("measureRest"):
            rest.set("measure", "yes")
        _insert_ordered(note, rest, _NOTE_POS)
    else:
        _set_pitch(note, name)
    dur = parse_frac(event.get("dur") or 0)
    ticks = None if (event.get("grace") and dur == 0) else _ticks(dur, divisions)
    _set_duration(note, ticks, event.get("type"), int(event.get("dots") or 0))
    tie = (event.get("tie") or {}).get(name) if name else None
    _set_ties(note, tie)
    v = _insert_ordered(note, ET.Element("voice"), _NOTE_POS)
    v.text = str(voice)
    _set_accidental(note, plan.get((id(event), index)) if name else None)
    _set_time_modification(note, event.get("tuplet"), event.get("tupletNormal"))
    if bracket and not chord:
        _set_tuplet_bracket(note, bracket)
    return note


def _build_group(event, divisions, voice, plan, bracket=None):
    pitches = event.get("pitches") or []
    n = max(1, len(pitches))
    return [_build_note(event, i, divisions, voice, plan, chord=(i > 0),
                        bracket=bracket)
            for i in range(n)]


def _tuplet_brackets(events):
    """連符の ``<tuplet>`` の start/stop を決める（同じ値が連続する塊の両端）。"""
    out = [None] * len(events)
    i = 0
    while i < len(events):
        tup = events[i].get("tuplet")
        if not tup:
            i += 1
            continue
        j = i
        while j + 1 < len(events) and events[j + 1].get("tuplet") == tup:
            j += 1
        out[i] = "start"
        if j != i:
            out[j] = "stop"
        i = j + 1
    return out


def _duration_el(tag, ticks):
    el = ET.Element(tag)
    ET.SubElement(el, "duration").text = str(ticks)
    return el


def _mid_attributes_element(entry):
    attrs = ET.Element("attributes")
    if entry.get("divisions") is not None:
        ET.SubElement(attrs, "divisions").text = str(entry["divisions"])
    if entry.get("key") is not None:
        attrs.append(key_element(entry["key"]))
    if entry.get("time") is not None:
        attrs.append(time_element(entry["time"], entry.get("timeSymbol")))
    if entry.get("clef") is not None:
        attrs.append(clef_element(entry["clef"]))
    return attrs


def _flush_mids(measure, pending, cursor, divisions, limit_index, limit_onset):
    """小節途中の ``<attributes>`` を出す。カーソルが合わなければ backup/forward を挟む。

    位置は ``index``（手前にある音符グループ数。:func:`review.score.scan_measure` が
    付ける）があればそれで、無ければ ``onset`` で決める。
    """
    while pending:
        entry = pending[0]
        idx = entry.get("index")
        if idx is not None:
            if limit_index is not None and idx > limit_index:
                break
        elif limit_onset is not None and parse_frac(entry["onset"]) > limit_onset:
            break
        pending.pop(0)
        want = parse_frac(entry["onset"])
        if want != cursor:
            delta = want - cursor
            tag = "forward" if delta > 0 else "backup"
            measure.append(_duration_el(tag, _ticks(abs(delta), divisions)))
            cursor = want
        measure.append(_mid_attributes_element(entry))
    return cursor


# --------------------------------------------------------------------------- build

def leading_attributes_element(content, divisions):
    """CellContent の ``attributes`` から先頭の ``<attributes>`` を作る。

    子要素の順序は MusicXML の規定どおり divisions -> key -> time -> clef。
    """
    a = content.get("attributes") or {}
    attrs = ET.Element("attributes")
    if divisions is not None:
        ET.SubElement(attrs, "divisions").text = str(divisions)
    if a.get("key") is not None:
        attrs.append(key_element(a["key"]))
    if a.get("time") is not None:
        attrs.append(time_element(a["time"], a.get("timeSymbol")))
    if a.get("clef") is not None:
        attrs.append(clef_element(a["clef"]))
    return attrs


def leading_attributes_slots(measure):
    """先頭の（最初の note/backup/forward より前の）``<attributes>`` を列挙する。"""
    out = []
    for child in measure:
        if child.tag in ("note", "backup", "forward"):
            break
        if child.tag == "attributes":
            out.append(child)
    return out


def _leading_insert_pos(measure):
    pos = 0
    for i, child in enumerate(measure):
        if child.tag == "print" or child.tag is ET.Comment:
            pos = i + 1
            continue
        break
    return pos


def rewrite_leading_attributes(measure, state, fields):
    """小節頭の ``<attributes>`` を、``fields`` のフィールドだけ出すように書き換える。

    ``divisions`` ``key`` ``time`` ``clef`` 以外の子要素（``<staff-details>`` 等）は
    そのまま残し、MusicXML の規定順に並べ直す。``fields`` が空で他の子要素も無ければ
    ``<attributes>`` 自体を削除する。
    """
    lead = leading_attributes_slots(measure)
    keep = []
    for el in lead:
        for c in el:
            if c.tag not in ("divisions", "key", "time", "clef"):
                keep.append(c)
    children = [state_element(f, state) for f in fields] + keep
    children.sort(key=lambda c: ATTRIBUTES_ORDER.index(c.tag)
                  if c.tag in ATTRIBUTES_ORDER else len(ATTRIBUTES_ORDER))
    if not children:
        for el in lead:
            measure.remove(el)
        normalize_measure_whitespace(measure)
        return None
    if lead:
        target = lead[0]
        for el in lead[1:]:
            measure.remove(el)
        for c in list(target):
            target.remove(c)
    else:
        target = ET.Element("attributes")
        measure.insert(_leading_insert_pos(measure), target)
    for c in children:
        target.append(c)
    normalize_measure_whitespace(measure, set([id(target)]))
    return target


def build_measure(content, divisions, number=None, implicit=None,
                  with_attributes=False):
    """CellContent から ``<measure>`` を作る。

    ``with_attributes=True`` なら先頭に ``<attributes>``（divisions/key/time/clef）を
    付ける（単独描画・往復テスト用）。apply の中では付けず、attributes の出し入れは
    正規化（apply.normalize_attributes）に任せる。

    連桁（``<beam>``）は付けない（UI は OSMD の autoBeam を使える）。
    臨時記号は調号と小節内の既出音から必要なものだけ付ける。
    """
    m = ET.Element("measure")
    if number is not None:
        m.set("number", str(number))
    if implicit:
        m.set("implicit", "yes")
    if with_attributes:
        m.append(leading_attributes_element(content, divisions))
    fill_measure_music(m, content, divisions)
    return m


def fill_measure_music(measure, content, divisions, plan=None):
    """``<measure>`` に、イベント列どおりの note/backup/forward を並べる。"""
    if plan is None:
        plan = accidental_plan(content)
    voices = content.get("voices") or {}
    mids = [copy.deepcopy(e) for e in (content.get("midAttributes") or [])]
    cursor = Fraction(0)
    first_voice = True
    emitted = 0
    for voice in sorted(voices, key=voice_sort_key):
        events = sorted(voices[voice], key=lambda e: parse_frac(e["onset"]))
        brackets = _tuplet_brackets(events)
        for ev, bracket in zip(events, brackets):
            onset = parse_frac(ev["onset"])
            if first_voice:
                cursor = _flush_mids(measure, mids, cursor, divisions, emitted, onset)
            if onset != cursor:
                delta = onset - cursor
                if delta > 0:
                    measure.append(_duration_el("forward", _ticks(delta, divisions)))
                else:
                    measure.append(_duration_el("backup", _ticks(-delta, divisions)))
                cursor = onset
            for note in _build_group(ev, divisions, voice, plan, bracket):
                measure.append(note)
            emitted += 1
            if not ev.get("grace"):
                cursor = onset + parse_frac(ev.get("dur") or 0)
        first_voice = False
    _flush_mids(measure, mids, cursor, divisions, None, None)
    return measure


# --------------------------------------------------------------------------- 突き合わせ

def _norm_event(ev):
    return (
        str(ev.get("onset")), str(ev.get("dur")), ev.get("type"),
        int(ev.get("dots") or 0), tuple(ev.get("pitches") or []),
        tuple(sorted((ev.get("tie") or {}).items())),
        ev.get("tuplet"), ev.get("tupletNormal"),
        bool(ev.get("grace")), bool(ev.get("measureRest")), bool(ev.get("hidden")),
    )


def _pair_cost(a, b):
    na, nb = _norm_event(a), _norm_event(b)
    if na == nb:
        return COST_EQUAL
    same_pitch = na[4] == nb[4]
    same_onset = na[0] == nb[0]
    same_dur = na[1] == nb[1]
    if same_pitch and na[1:] == nb[1:]:
        return COST_SHIFT
    if same_pitch:
        return COST_SAME_PITCH
    if same_onset and same_dur:
        return COST_SAME_ONSET_DUR
    if same_onset:
        return COST_SAME_ONSET
    return COST_OTHER


def align_events(old_events, new_events):
    """2 つのイベント列を突き合わせ、``[(op, old_index, new_index, cost), ...]`` を返す。

    op は ``'eq'`` / ``'mod'`` / ``'ins'`` / ``'del'``。
    """
    n, m = len(old_events), len(new_events)
    inf = float("inf")
    dp = [[inf] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for i in range(n + 1):
        for j in range(m + 1):
            cur = dp[i][j]
            if cur == inf:
                continue
            if i < n and j < m:
                c = _pair_cost(old_events[i], new_events[j])
                if cur + c < dp[i + 1][j + 1]:
                    dp[i + 1][j + 1] = cur + c
                    back[i + 1][j + 1] = ("eq" if c == COST_EQUAL else "mod", c)
            if i < n and cur + COST_DELETE < dp[i + 1][j]:
                dp[i + 1][j] = cur + COST_DELETE
                back[i + 1][j] = ("del", COST_DELETE)
            if j < m and cur + COST_INSERT < dp[i][j + 1]:
                dp[i][j + 1] = cur + COST_INSERT
                back[i][j + 1] = ("ins", COST_INSERT)
    ops = []
    i, j = n, m
    while i > 0 or j > 0:
        op, cost = back[i][j]
        if op in ("eq", "mod"):
            ops.append((op, i - 1, j - 1, cost))
            i -= 1
            j -= 1
        elif op == "del":
            ops.append((op, i - 1, None, cost))
            i -= 1
        else:
            ops.append((op, None, j - 1, cost))
            j -= 1
    ops.reverse()
    return ops


# --------------------------------------------------------------------------- 空白

def _detect_indent(measure):
    child = measure.text if (measure.text and "\n" in measure.text) else "\n      "
    close = measure.tail if (measure.tail and "\n" in measure.tail) else "\n    "
    kids = list(measure)
    if kids and kids[-1].tail and "\n" in kids[-1].tail:
        close = kids[-1].tail
    return child, close


def indent_subtree(el, prefix, unit="  "):
    """新しく作った部分木にインデントを入れる（text/tail が無いところだけ）。"""
    kids = list(el)
    if kids:
        if not el.text or not el.text.strip():
            el.text = prefix + unit
        for i, k in enumerate(kids):
            indent_subtree(k, prefix + unit, unit)
            if not k.tail or not k.tail.strip():
                k.tail = prefix + unit if i < len(kids) - 1 else prefix
    return el


def normalize_measure_whitespace(measure, new_ids=None):
    """小節の直下の並びの空白を整える。``new_ids`` の要素は中身もインデントする。"""
    child_indent, close_indent = _detect_indent(measure)
    unit = "  "
    kids = list(measure)
    if not kids:
        measure.text = None
        return measure
    if not measure.text or not measure.text.strip():
        measure.text = child_indent
    for i, k in enumerate(kids):
        if new_ids is None or id(k) in new_ids:
            indent_subtree(k, child_indent, unit)
        want = child_indent if i < len(kids) - 1 else close_indent
        if not k.tail or not k.tail.strip():
            k.tail = want
    return measure


# --------------------------------------------------------------------------- edit

def _group_index(measure):
    return dict((id(el), i) for i, el in enumerate(measure))


def _remove_notes(measure, notes):
    for note in notes:
        try:
            measure.remove(note)
        except ValueError:
            pass


def _apply_event_to_group(notes, event, divisions, voice, plan, measure):
    """既存の ``<note>`` 群を ``event`` に合わせて書き換える。新しい要素を返す。"""
    pitches = event.get("pitches") or []
    want = max(1, len(pitches))
    created = []
    # 余分な音符を落とす
    for extra in notes[want:]:
        measure.remove(extra)
    notes = notes[:want]
    # 足りない音符を足す（和音の追加）
    while len(notes) < want:
        i = len(notes)
        note = _build_note(event, i, divisions, voice, plan, chord=True)
        pos = list(measure).index(notes[-1]) + 1
        measure.insert(pos, note)
        notes.append(note)
        created.append(note)
    dur = parse_frac(event.get("dur") or 0)
    ticks = None if (event.get("grace") and dur == 0) else _ticks(dur, divisions)
    for i, note in enumerate(notes):
        name = pitches[i] if i < len(pitches) else None
        if name is None:
            rest = note.find("rest")
            if rest is None:
                _set_pitch(note, None)
                rest = note.find("rest")
            if event.get("measureRest"):
                rest.set("measure", "yes")
            elif "measure" in rest.attrib:
                del rest.attrib["measure"]
        else:
            _set_pitch(note, name)
        _set_duration(note, ticks, event.get("type"), int(event.get("dots") or 0))
        _set_ties(note, (event.get("tie") or {}).get(name) if name else None)
        _set_accidental(note, plan.get((id(event), i)) if name else None)
        _set_time_modification(note, event.get("tuplet"), event.get("tupletNormal"))
        if event.get("hidden"):
            note.set("print-object", "no")
        elif note.get("print-object") == "no":
            del note.attrib["print-object"]
        if event.get("grace") and note.find("grace") is None:
            _insert_ordered(note, ET.Element("grace"), _NOTE_POS)
        elif not event.get("grace") and note.find("grace") is not None:
            note.remove(note.find("grace"))
    return notes, created


def _carry_over(old_measures, new_measures, divisions):
    """作り直しのとき ``<print>`` ``<barline>`` ``<direction>`` を引き継ぐ。"""
    if not new_measures:
        return
    first_old, last_old = old_measures[0], old_measures[-1]
    for pr in first_old.findall("print"):
        new_measures[0].insert(0, copy.deepcopy(pr))
    for bl in last_old.findall("barline"):
        if bl.get("location") == "left":
            new_measures[0].insert(0, copy.deepcopy(bl))
        else:
            new_measures[-1].append(copy.deepcopy(bl))
    # <direction> は元の onset に近い位置に置く
    for k, old in enumerate(old_measures):
        target = new_measures[min(k, len(new_measures) - 1)]
        onsets = {}
        cur = Fraction(0)
        for child in old:
            if child.tag == "direction":
                onsets.setdefault(id(child), cur)
            elif child.tag == "note":
                if child.find("chord") is None and child.find("grace") is None:
                    cur += _note_duration(child, divisions)
            elif child.tag == "backup":
                cur -= _note_duration(child, divisions)
            elif child.tag == "forward":
                cur += _note_duration(child, divisions)
        for child in old.findall("direction"):
            onset = onsets.get(id(child), Fraction(0))
            _insert_direction(target, copy.deepcopy(child), onset, divisions)


def _note_duration(el, divisions):
    d = el.findtext("duration")
    if not d:
        return Fraction(0)
    return Fraction(int(d), divisions)


def _insert_direction(measure, direction, onset, divisions):
    cur = Fraction(0)
    for i, child in enumerate(list(measure)):
        if child.tag == "note":
            if child.find("chord") is None:
                if cur >= onset:
                    measure.insert(i, direction)
                    return
                if child.find("grace") is None:
                    cur += _note_duration(child, divisions)
        elif child.tag == "backup":
            cur -= _note_duration(child, divisions)
        elif child.tag == "forward":
            cur += _note_duration(child, divisions)
    measure.append(direction)


def _rebuild_measure(measure, content, divisions, number=None):
    new = ET.Element("measure")
    for key, value in measure.attrib.items():
        if key == "width":
            continue
        new.set(key, value)
    if number is not None:
        new.set("number", str(number))
    fill_measure_music(new, content, divisions)
    _carry_over([measure], [new], divisions)
    normalize_measure_whitespace(new)
    new.tail = measure.tail
    changes = [{"kind": "rebuild", "voice": None, "onset": None, "pitches": None,
                "notes": [n for n in new.iter("note")]}]
    return new, changes


def build_replacement(old_measures, contents, divisions, numbers=None):
    """``len(contents)`` 個の小節で ``old_measures`` を置き換える（k≠1 の分割/結合）。

    ``<print>`` ``<barline>`` ``<direction>`` は元の小節から引き継ぐ。
    返り値は ``(new_measures, changes)``。
    """
    news = []
    for j, content in enumerate(contents):
        m = ET.Element("measure")
        for key, value in old_measures[0].attrib.items():
            if key in ("width",):
                continue
            m.set(key, value)
        if j > 0 and "implicit" in m.attrib:
            del m.attrib["implicit"]
        if numbers is not None and j < len(numbers) and numbers[j] is not None:
            m.set("number", str(numbers[j]))
        elif j > 0:
            base_number = old_measures[-1].get("number")
            try:
                m.set("number", str(int(base_number) + j))
            except (TypeError, ValueError):
                m.set("number", "%s-%d" % (base_number, j + 1))
        fill_measure_music(m, content, divisions)
        news.append(m)
    _carry_over(old_measures, news, divisions)
    for m in news:
        normalize_measure_whitespace(m)
        m.tail = old_measures[0].tail
    changes = []
    for j, m in enumerate(news):
        changes.append({"kind": "rebuild", "voice": None, "onset": None,
                        "pitches": None, "measureOffset": j,
                        "notes": [n for n in m.iter("note")]})
    return news, changes


def edit_measure(measure_elem, new_content, divisions, number=None,
                 force_rebuild=False):
    """既存の ``<measure>`` を提案のイベント列に合わせて書き換える。

    返り値は ``(new_measure, changes)``。``changes`` の各要素は
    ``{'kind': 'modify'|'insert'|'delete'|'rebuild', 'voice', 'onset', 'pitches',
    'notes': [<note> の Element, ...]}``（UI の色付け用）。

    変更が 1 つも無ければ、元の小節の複製をそのまま返す（``changes`` は空）。
    突き合わせが成立しない（同じと見なせる音符が新イベント列の半分未満）ときは
    作り直して ``<direction>`` ``<print>`` ``<barline>`` を引き継ぐ。
    """
    work = copy.deepcopy(measure_elem)
    st = initial_state()
    st["divisions"] = divisions
    rec = scan_measure(work, st)
    old_voices = rec["voices"]
    group_of = {}
    for g in rec["groups"]:
        group_of[id(g["event"])] = g

    new_voices = new_content.get("voices") or {}
    plan = accidental_plan(new_content)

    all_voices = sorted(set(old_voices) | set(new_voices), key=voice_sort_key)
    total_new = sum(len(v) for v in new_voices.values())
    total_old = sum(len(v) for v in old_voices.values())
    per_voice = {}
    kept = 0
    for voice in all_voices:
        olds = sorted(old_voices.get(voice, []), key=lambda e: parse_frac(e["onset"]))
        news = sorted(new_voices.get(voice, []), key=lambda e: parse_frac(e["onset"]))
        ops = align_events(olds, news)
        per_voice[voice] = (olds, news, ops)
        for op, oi, nj, cost in ops:
            if op in ("eq", "mod") and cost <= KEEP_COST:
                kept += 1

    # 「同じ音符」と見なせたものが新旧どちらかの半分に満たなければ作り直す。
    mid_changed = _norm_mid(rec["mid"]) != _norm_mid(new_content.get("midAttributes"))
    biggest = max(total_new, total_old)
    rebuild = force_rebuild or mid_changed or (biggest > 0 and kept * 2 < biggest)
    if rebuild:
        return _rebuild_measure(measure_elem, new_content, divisions, number=number)

    changes = []
    new_ids = set()
    dirty = False
    for voice in all_voices:
        olds, news, ops = per_voice[voice]
        for op, oi, nj, cost in ops:
            if op == "eq":
                continue
            dirty = True
            if op == "mod":
                g = group_of[id(olds[oi])]
                notes, created = _apply_event_to_group(
                    g["notes"], news[nj], divisions, voice, plan, work)
                g["notes"] = notes
                new_ids.update(id(n) for n in created)
                changes.append({"kind": "modify", "voice": voice,
                                "onset": news[nj]["onset"],
                                "pitches": list(news[nj].get("pitches") or []),
                                "notes": list(notes)})
            elif op == "del":
                g = group_of[id(olds[oi])]
                _remove_notes(work, g["notes"])
                changes.append({"kind": "delete", "voice": voice,
                                "onset": olds[oi]["onset"],
                                "pitches": list(olds[oi].get("pitches") or []),
                                "notes": []})
                g["notes"] = []
            else:
                ev = news[nj]
                notes = _build_group(ev, divisions, voice, plan)
                anchor = _insert_anchor(work, olds, ops, oi, nj, group_of)
                for k, note in enumerate(notes):
                    work.insert(anchor + k, note)
                new_ids.update(id(n) for n in notes)
                group_of[id(ev)] = {"voice": voice, "onset": parse_frac(ev["onset"]),
                                    "event": ev, "notes": notes}
                changes.append({"kind": "insert", "voice": voice,
                                "onset": ev["onset"],
                                "pitches": list(ev.get("pitches") or []),
                                "notes": list(notes)})
    if not dirty:
        out = copy.deepcopy(measure_elem)
        if number is not None:
            out.set("number", str(number))
        return out, []

    _rebuild_cursors(work, new_voices, divisions, new_ids)
    # 書き換えた音符の中に作った <pitch> 等にもインデントを入れる
    # （indent_subtree は text/tail が空のところだけ埋めるので、元の空白は壊れない）
    for ch in changes:
        new_ids.update(id(n) for n in (ch.get("notes") or []))
    normalize_measure_whitespace(work, new_ids)
    if number is not None:
        work.set("number", str(number))
    work.tail = measure_elem.tail
    return work, changes


def _norm_mid(mid):
    """midAttributes の比較用の正規形（位置ヒントの ``index`` は無視する）。"""
    out = []
    for entry in mid or []:
        out.append(tuple(sorted((k, v) for k, v in entry.items()
                                if v is not None and k != "index")))
    return out


def _insert_anchor(measure, olds, ops, oi, nj, group_of):
    """挿入位置（measure の子 index）を決める。後続の生き残り音符の手前に入れる。"""
    seen = False
    for op, o, n, _ in ops:
        if op == "ins" and n == nj:
            seen = True
            continue
        if not seen:
            continue
        if op in ("eq", "mod") and o is not None:
            g = group_of.get(id(olds[o]))
            if g and g["notes"]:
                try:
                    return list(measure).index(g["notes"][0])
                except ValueError:
                    pass
    # 後ろに生き残りが無ければ、直前の生き残りの直後
    prev = None
    for op, o, n, _ in ops:
        if op == "ins" and n == nj:
            break
        if op in ("eq", "mod") and o is not None:
            prev = group_of.get(id(olds[o]))
    if prev and prev["notes"]:
        try:
            return list(measure).index(prev["notes"][-1]) + 1
        except ValueError:
            pass
    return len(measure)


def _rebuild_cursors(measure, new_voices, divisions, new_ids):
    """``<backup>`` / ``<forward>`` を貼り直す。

    既存の backup/forward は全部落とし、声部ごとに「文書順の n 番目の音符グループ =
    提案の n 番目のイベント」と対応付けて、カーソルが合わない所にだけ入れ直す。
    """
    kids = [c for c in measure if c.tag not in ("backup", "forward")]
    notes = [c for c in kids if c.tag == "note"]
    queues = {}
    for voice, evs in new_voices.items():
        queues[voice] = sorted(evs, key=lambda e: parse_frac(e["onset"]))
    info = {}
    cursor_by_voice = {}
    for child in notes:
        voice = child.findtext("voice") or "1"
        is_chord = child.find("chord") is not None
        q = queues.get(voice) or []
        i = cursor_by_voice.get(voice, 0)
        if is_chord:
            i = max(0, i - 1)
        if i >= len(q):
            info[id(child)] = None
            continue
        ev = q[i]
        info[id(child)] = ev
        if not is_chord:
            cursor_by_voice[voice] = i + 1
    out = []
    cur = Fraction(0)
    for child in kids:
        if child.tag != "note":
            out.append(child)
            continue
        ev = info.get(id(child))
        if ev is None or child.find("chord") is not None:
            out.append(child)
            continue
        onset = parse_frac(ev["onset"])
        if onset != cur:
            delta = onset - cur
            tag = "forward" if delta > 0 else "backup"
            el = _duration_el(tag, _ticks(abs(delta), divisions))
            new_ids.add(id(el))
            out.append(el)
            cur = onset
        out.append(child)
        if not ev.get("grace"):
            cur = onset + parse_frac(ev.get("dur") or 0)
    measure[:] = out


# --------------------------------------------------------------------------- 色付け

def colorize(changes, color=CHANGE_COLOR):
    """``edit_measure`` の変更一覧にある ``<note>`` に ``color`` を付ける。"""
    for ch in changes:
        for note in ch.get("notes") or []:
            note.set("color", color)
    return changes
