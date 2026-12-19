#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/repitch.py -- 音部記号・調号の修正に伴う「音高の決定的な付け替え」。

Python 3.8 / stdlib のみ。仕様は docs/specs/review-data-marks.md の
「音高の付け替え（repitch）」節。

Audiveris が音部記号や調号を読み違えると、その小節の音符は「**五線上の位置は
正しいのに**、音名（step/octave/alter）が間違った音部記号・調号で解釈されたもの」
になる。フェーズ 1（構造）のレビューで人が「この小節の音部記号は C3 ではなく G2」と
承認したとき、各音符の五線上の位置を保ったまま正しい音名を計算し直すのがここ。
AI に読ませる必要の無い決定的な変換。

    from review.repitch import reclef_cell
    out = reclef_cell(score, 'P3', 11, {'clef': 'C3'}, [{'onset': '4', 'clef': 'G2'}])
    out['content']    # CellContent（attributes / midAttributes / voices）
    out['changed']    # bool
    out['warnings']   # [str, ...]

補助（純関数。テストしやすいように単体で使える）::

    pitch_to_position('G', 4, 'G2')   # 2  （ト音記号の第 2 線）
    position_to_pitch(2, 'C3')        # ('A', 3)
    key_alter_for(-3, 'B')            # -1
    accidental_alter('natural')       # 0
"""

import copy
import re

from .score import format_pitch, key_alters, parse_frac, parse_pitch, voice_sort_key

# --------------------------------------------------------------------------- 定数

#: 全音階の音名（C を 0 とする並び。オクターブは C で上がる = MusicXML の <octave>）
STEPS = ("C", "D", "E", "F", "G", "A", "B")
STEP_INDEX = dict((s, i) for i, s in enumerate(STEPS))

#: 音部記号の記号 -> その記号が指す音（G 記号は G4、F 記号は F3、C 記号は C4）。
#: その音が ``<line>`` の線の上に来る。
CLEF_REFERENCE = {"G": ("G", 4), "F": ("F", 3), "C": ("C", 4)}

#: ``<accidental>`` の値 -> alter。MusicXML の accidental-value のうち、
#: 半音単位で alter に落ちるものだけ（微分音・括弧付きの異綴りは対象外）。
ACCIDENTAL_ALTER = {
    "double-flat": -2, "flat-flat": -2,
    "flat": -1, "natural-flat": -1,
    "natural": 0,
    "sharp": 1, "natural-sharp": 1,
    "double-sharp": 2, "sharp-sharp": 2,
    "triple-flat": -3, "triple-sharp": 3,
}

#: ``'G2'`` / ``'G2(-1)'`` を分解する（score.clef_string の逆）
_CLEF_RE = re.compile(r"^([A-Za-z]+)(\d+)(?:\((-?\d+)\))?$")


class RepitchError(ValueError):
    """音部記号が対応外・未確定など、付け替えができないとき。"""


# --------------------------------------------------------------------------- 純関数

def diatonic_number(step, octave):
    """``('C', 4)`` -> 28。全音階の通し番号（C4 = 4*7+0）。"""
    key = str(step).upper()
    if key not in STEP_INDEX:
        raise RepitchError("音名が不正です: %r" % (step,))
    return int(octave) * 7 + STEP_INDEX[key]


def from_diatonic_number(number):
    """28 -> ``('C', 4)``。:func:`diatonic_number` の逆。"""
    n = int(number)
    return STEPS[n % 7], n // 7


def parse_clef(clef_str):
    """``'G2'`` -> ``('G', 2, 0)``、``'G2(-1)'`` -> ``('G', 2, -1)``。

    対応するのは ``G`` / ``F`` / ``C`` に線番号 1-5 が付いたもの（G1 G2 / F3 F4 F5 /
    C1..C5）とそのオクターブ移高付き。``percussion`` ``TAB`` ``none`` や
    ``<line>`` の無い記号は :class:`RepitchError`。
    """
    if clef_str is None:
        raise RepitchError("音部記号が未確定です（clef が None）")
    m = _CLEF_RE.match(str(clef_str).strip())
    if not m:
        raise RepitchError("対応していない音部記号です: %r" % (clef_str,))
    sign = m.group(1).upper()
    if sign not in CLEF_REFERENCE:
        raise RepitchError("対応していない音部記号です: %r" % (clef_str,))
    line = int(m.group(2))
    if not 1 <= line <= 5:
        raise RepitchError("音部記号の線番号が範囲外です: %r" % (clef_str,))
    octave_change = int(m.group(3)) if m.group(3) else 0
    return sign, line, octave_change


def pitch_to_position(step, octave, clef):
    """音名 -> **五線上の位置**（第 1 線 = 0、線と間で 1 ずつ増える整数。上が正）。

    ``<clef-octave-change>`` は「同じ位置が 1 オクターブ違う音を表す」という意味で
    効く（MusicXML の ``<pitch>`` は移高後の実音。``G2(-1)`` の第 2 線は G3）。
    """
    sign, line, octave_change = parse_clef(clef)
    ref_step, ref_octave = CLEF_REFERENCE[sign]
    return (diatonic_number(step, octave)
            - diatonic_number(ref_step, ref_octave)
            - 7 * octave_change
            + 2 * (line - 1))


def position_to_pitch(position, clef):
    """**五線上の位置** -> ``(step, octave)``。:func:`pitch_to_position` の逆。"""
    sign, line, octave_change = parse_clef(clef)
    ref_step, ref_octave = CLEF_REFERENCE[sign]
    return from_diatonic_number(diatonic_number(ref_step, ref_octave)
                                + 7 * octave_change
                                + int(position)
                                - 2 * (line - 1))


def key_alter_table(fifths):
    """調号 fifths -> ``{'C': 0, 'D': 0, ..., 'B': -1}``（7 音すべて入る）。"""
    table = dict((s, 0) for s in STEPS)
    table.update(key_alters(fifths))
    return table


def key_alter_for(fifths, step):
    """調号 fifths がその音名に与える alter（変化しなければ 0）。"""
    return key_alters(fifths).get(str(step).upper(), 0)


def accidental_alter(text):
    """``<accidental>`` の値 -> alter。対応外・None なら None。"""
    if text is None:
        return None
    return ACCIDENTAL_ALTER.get(str(text).strip().lower())


# --------------------------------------------------------------------------- 内部

def _effective(mid, base_value, field, group_index, onset):
    """小節頭の値に ``midAttributes`` を畳み込んだ、その音符の時点の有効値。

    ``index``（その ``<attributes>`` より前にある音符グループの数）があれば
    それで区切る。無ければ ``onset`` で区切る（仕様 §2.2。``<backup>`` の後ろに
    音部記号を置く出力が実在するので、index があるときはそちらが正しい）。
    """
    value = base_value
    for entry in mid or []:
        if not isinstance(entry, dict):
            continue
        if field not in entry or entry[field] is None:
            continue
        index = entry.get("index")
        if index is not None:
            if int(index) <= group_index:
                value = entry[field]
        else:
            try:
                at = parse_frac(entry.get("onset", 0))
            except (ValueError, ZeroDivisionError):
                continue
            if at <= onset:
                value = entry[field]
    return value


def _norm_mid(mid):
    """比較用の正規化（``index`` は位置のヒントで内容ではないので落とす）。"""
    out = []
    for entry in mid or []:
        if isinstance(entry, dict):
            out.append(tuple(sorted((k, v) for k, v in entry.items() if k != "index")))
        else:
            out.append(entry)
    return out


def _same_content(a, b):
    return (a["attributes"] == b["attributes"]
            and _norm_mid(a["midAttributes"]) == _norm_mid(b["midAttributes"])
            and a["voices"] == b["voices"])


def _prev_tie_start(score, part_id, idx, voice, name):
    """前のセルに ``name`` のタイ起点があるか（あれば ``(voice, onset)``、無ければ None）。

    前セルは今回の変換対象ではないので、その音の音名は現状のまま = ``name``。
    同じ声部を優先し、その中で一番後ろの音を取る。
    """
    if idx <= 0:
        return None
    try:
        prev = score.cell_content(part_id, idx - 1)
    except (IndexError, KeyError, ValueError):
        return None
    same_voice = []
    other = []
    for v, events in (prev.get("voices") or {}).items():
        for ev in events:
            kind = (ev.get("tie") or {}).get(name)
            if not kind or "start" not in kind:
                continue
            if name not in (ev.get("pitches") or []):
                continue
            item = (parse_frac(ev.get("onset", 0)), v)
            (same_voice if v == voice else other).append(item)
    pool = same_voice or other
    if not pool:
        return None
    onset, v = max(pool, key=lambda t: (t[0], voice_sort_key(t[1])))
    return (v, onset)


# --------------------------------------------------------------------------- 本体

def reclef_cell(score, part_id, idx, new_attributes, new_mid_attributes=None):
    """``(part_id, idx)`` のセルの attributes / midAttributes を差し替え、
    各音符の五線上の位置を保ったまま音名を計算し直した CellContent を返す。

    引数:
        score               :class:`review.score.Score`
        part_id, idx        セル（idx は文書順 0 始まり）
        new_attributes      CellContent の ``attributes`` と同じ形
                            （``time`` ``timeSymbol`` ``key`` ``clef``）。
                            **省略されたキーは現状のまま**
        new_mid_attributes  ``[{"onset": "2", "clef": "G2"}, ...]``。
                            ``None`` なら現状の midAttributes を維持、``[]`` なら全削除

    戻り値:
        ``{"content": CellContent, "changed": bool, "warnings": [str, ...]}``

    規則（詳細は docs/specs/review-data-marks.md）:

    1. 五線上の位置は「現状の音名」と「その音符の時点で有効だった**現状の**音部記号」
       から求め、同じ位置を「**新しい**音部記号」で読み直す。
    2. alter は (a) ``<accidental>`` があればその値、(b) 無ければ同じ小節内で
       同じ ``(step, octave)`` に先行する明示の臨時記号（声部をまたぐ）、
       (c) それも無ければ**新しい調号**。前の小節からタイで入ってくる音は
       タイの起点の alter を保つ（保てないときは warnings）。
    3. 音部記号も調号も実質変わらなければ voices は触らない。
    4. 休符・音価・onset・タイの種類・連符・grace・声部は変えない。和音は音ごとに変換。
    """
    warnings = []
    seen_warnings = set()

    def warn(msg):
        if msg not in seen_warnings:
            seen_warnings.add(msg)
            warnings.append(msg)

    current = score.cell_content(part_id, idx)
    record = score.record(part_id, idx)
    cell = "%s:%d" % (part_id, idx)

    # -- 新しい attributes / midAttributes ---------------------------------
    cur_attrs = current["attributes"]
    new_attrs = dict(cur_attrs)
    for key in (new_attributes or {}):
        if key in ("time", "timeSymbol", "key", "clef"):
            new_attrs[key] = new_attributes[key]
        else:
            warn("%s: attributes の未知のキー %r は無視しました" % (cell, key))
    new_attrs = {"time": new_attrs.get("time"), "timeSymbol": new_attrs.get("timeSymbol"),
                 "key": new_attrs.get("key"), "clef": new_attrs.get("clef")}

    cur_mid = current["midAttributes"]
    if new_mid_attributes is None:
        new_mid = copy.deepcopy(cur_mid)
    else:
        new_mid = copy.deepcopy(list(new_mid_attributes))

    # -- voices を組み直す（cell_content と同じ作り方。グループとの対応を保つ） --
    groups = record["groups"]
    voices = {}
    events = []
    for group in groups:
        event = copy.deepcopy(group["event"])
        voices.setdefault(group["voice"], []).append(event)
        events.append(event)
    for evs in voices.values():
        evs.sort(key=lambda e: parse_frac(e["onset"]))

    content = {"attributes": new_attrs, "midAttributes": new_mid, "voices": voices}

    # -- 規則 3: 音部記号も調号も実質変わらなければ音高は触らない ------------
    plans = []
    needs_repitch = False
    for gi, group in enumerate(groups):
        onset = group["onset"]
        old_clef = _effective(cur_mid, cur_attrs.get("clef"), "clef", gi, onset)
        new_clef = _effective(new_mid, new_attrs.get("clef"), "clef", gi, onset)
        new_key = _effective(new_mid, new_attrs.get("key"), "key", gi, onset)
        plans.append((old_clef, new_clef, new_key))
        old_key = _effective(cur_mid, cur_attrs.get("key"), "key", gi, onset)
        if old_clef != new_clef or old_key != new_key:
            needs_repitch = True

    if needs_repitch:
        _repitch_events(score, part_id, idx, groups, events, plans, warn, cell)

    return {"content": content,
            "changed": not _same_content(content, current),
            "warnings": warnings}


def _repitch_events(score, part_id, idx, groups, events, plans, warn, cell):
    """``events``（groups と同じ並び）の ``pitches`` / ``tie`` をその場で書き換える。"""
    explicit = {}          # (step, octave) -> alter （小節内の明示の臨時記号）
    open_ties = {}         # voice -> set(現状の音名)  この小節で始まったタイ

    order = sorted(range(len(groups)),
                   key=lambda i: (groups[i]["onset"],
                                  voice_sort_key(groups[i]["voice"]), i))

    for gi in order:
        group = groups[gi]
        event = events[gi]
        old_clef, new_clef, new_key = plans[gi]
        old_names = list(event.get("pitches") or [])
        if not old_names:
            continue                                   # 休符

        voice = group["voice"]
        open_v = open_ties.setdefault(voice, set())
        old_tie = dict(event.get("tie") or {})

        try:
            parse_clef(old_clef)
            parse_clef(new_clef)
        except RepitchError as exc:
            # 音符ごとに出すと同じ文が並ぶので、音部記号 1 つにつき 1 件にまとめる
            warn("%s: %s（この音部記号で読まれる音符の音高は変えません）" % (cell, exc))
            _advance_ties(old_names, old_tie, open_v)
            continue

        new_names = []
        for i, old_name in enumerate(old_names):
            try:
                step, old_alter, octave = parse_pitch(old_name)
            except ValueError:
                warn("%s: 音名として読めない音 %r はそのままにしました" % (cell, old_name))
                new_names.append(old_name)
                continue

            position = pitch_to_position(step, octave, old_clef)
            new_step, new_octave = position_to_pitch(position, new_clef)

            note_el = group["notes"][i] if i < len(group["notes"]) else None
            acc_text = note_el.findtext("accidental") if note_el is not None else None
            acc = accidental_alter(acc_text)
            if acc_text is not None and acc is None:
                warn("%s: 対応していない <accidental> %r は無視しました（調号で決めます）"
                     % (cell, acc_text))

            kind = old_tie.get(old_name) or ""
            incoming = "stop" in kind and old_name not in open_v

            if acc is not None:
                new_alter = acc
                explicit[(new_step, new_octave)] = new_alter
            elif incoming and _prev_tie_start(score, part_id, idx, voice, old_name):
                if (step, octave) == (new_step, new_octave):
                    new_alter = old_alter
                    explicit[(new_step, new_octave)] = new_alter
                else:
                    warn("%s: onset %s の %s は前の小節からのタイですが、付け替えで %s に"
                         "なるため起点と食い違います（前のセルも同じ音部記号・調号に"
                         "直してください）"
                         % (cell, event.get("onset"), old_name,
                            format_pitch(new_step, None, new_octave)))
                    new_alter = _default_alter(explicit, new_step, new_octave, new_key)
            else:
                if incoming:
                    warn("%s: onset %s の %s はタイの終点ですが、前のセルに起点が"
                         "見つかりません（調号で alter を決めました）"
                         % (cell, event.get("onset"), old_name))
                new_alter = _default_alter(explicit, new_step, new_octave, new_key)

            new_names.append(format_pitch(new_step, new_alter, new_octave))

        event["pitches"] = new_names
        if old_tie:
            new_tie = {}
            for i, old_name in enumerate(old_names):
                if old_name in old_tie:
                    new_tie[new_names[i]] = old_tie[old_name]
            for k, v in old_tie.items():
                if k not in old_names:
                    new_tie.setdefault(k, v)
            event["tie"] = new_tie
        _advance_ties(old_names, old_tie, open_v)


def _default_alter(explicit, step, octave, fifths):
    """明示の臨時記号の引き継ぎ、無ければ新しい調号。"""
    if (step, octave) in explicit:
        return explicit[(step, octave)]
    return key_alter_for(fifths, step)


def _advance_ties(old_names, old_tie, open_v):
    for old_name in old_names:
        kind = old_tie.get(old_name) or ""
        if "stop" in kind and "start" not in kind:
            open_v.discard(old_name)
        if "start" in kind:
            open_v.add(old_name)
