#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/evtext.py -- イベント列テキスト <-> CellContent の相互変換と検証。

Python 3.8 / stdlib のみ。

テキスト表記は ``tools/dump_mxl.py`` の ``serialize_display_line`` と同じ語彙
（``v<voice> @<onset> <pitches> <type[.dots]> ...``）に揃えるが、dump_mxl は
生の ``<duration>`` チック値（``d=...``）を出すのに対し、ここでは
CellContent の ``dur``（4 分音符単位の分数）を type/dots/tuplet から
**復元可能な限り復元**し、復元できない（または元の値と一致しない）ときだけ
明示の ``dur=...`` トークンを付ける。AI に「音価は type から自明」という
負担を極力減らすための設計（検証で実績のある表記に、AI が書きやすい省略を足したもの）。

1 行の文法（空白区切り、順不同の任意トークンを含む）::

    v<voice> @<onset> <pitches> <type>[.<dots>] [<actual>:<normal>] [tupnorm=<type>]
             [grace] [tie=<kind>] [tie(<pitch>)=<kind>[,tie(<pitch>)=<kind>...]]
             [dur=<frac>] [hidden]

    <pitches>  "R"（休符）、または "+" 区切りの音名（低い方から文書順、和音）
    <type>     dump_mxl / MusicXML の <type> 値（quarter, eighth, 16th, ...）。
               ``measure-rest``（全休符 measureRest=true）、``-``（<type> 無し）も可
    <kind>     start / stop / stop+start

例（仕様書の例そのもの）::

    v1 @0   Bb4 eighth
    v1 @1/2 Eb3+Bb3 eighth tie=start

主要 API::

    voices_to_lines(voices) -> [str, ...]                  # CellContent -> テキスト（AI に見せる現状表示用）
    parse_events_text(text) -> (voices, errors)             # テキスト -> CellContent の voices（errors があれば要再試行）
    validate_voices(voices, time_str) -> (hard_errors, warnings)
    diff_cell_content(old, new) -> {voice: [change, ...]}   # 声部ごとの差分（マーク合成・採点の共通関数）
    cells_equal(old, new) -> bool
"""

import re
from fractions import Fraction

from . import score as _score
from .score import fmt_frac, parse_frac, parse_pitch, voice_sort_key

# --------------------------------------------------------------------------- 音価

#: <type> -> 4 分音符単位の音価（付点・連符を掛ける前の基準値）
TYPE_DUR = {
    "1024th": Fraction(1, 256), "512th": Fraction(1, 128), "256th": Fraction(1, 64),
    "128th": Fraction(1, 32), "64th": Fraction(1, 16), "32nd": Fraction(1, 8),
    "16th": Fraction(1, 4), "eighth": Fraction(1, 2), "quarter": Fraction(1),
    "half": Fraction(2), "whole": Fraction(4), "breve": Fraction(8),
    "long": Fraction(16), "maxima": Fraction(32),
}

TIE_KINDS = ("start", "stop", "stop+start")


class EvTextError(Exception):
    """1 行の構文エラー（``line_no``/``line_text`` を持つ）。"""

    def __init__(self, message, line_no=None, line_text=None):
        Exception.__init__(self, message)
        self.message = message
        self.line_no = line_no
        self.line_text = line_text

    def __str__(self):
        if self.line_no is not None:
            return "行%d: %s (%r)" % (self.line_no, self.message, self.line_text)
        return self.message


def dots_factor(dots):
    """付点 n 個の倍率（2 - (1/2)^n）。"""
    dots = int(dots or 0)
    if dots <= 0:
        return Fraction(1)
    return Fraction(2) - Fraction(1, 2 ** dots)


def duration_from_type(type_str, dots=0, tuplet=None):
    """type/dots/tuplet から 4 分音符単位の音価を復元する。復元できなければ None。"""
    if not type_str:
        return None
    base = TYPE_DUR.get(str(type_str).strip().lower())
    if base is None:
        return None
    dur = base * dots_factor(dots)
    if tuplet:
        actual, _, normal = str(tuplet).partition(":")
        try:
            dur = dur * Fraction(int(normal.strip()), int(actual.strip()))
        except (ValueError, ZeroDivisionError):
            return None
    return dur


# --------------------------------------------------------------------------- pitches

def format_pitch_list(pitches):
    if not pitches:
        return "R"
    return "+".join(pitches)


def parse_pitch_list(token, line_no=None, line_text=None):
    if token == "R":
        return []
    names = token.split("+")
    out = []
    for name in names:
        try:
            parse_pitch(name)
        except ValueError:
            raise EvTextError("音名の書式が不正: %r" % (name,), line_no, line_text)
        out.append(name)
    return out


# --------------------------------------------------------------------------- type

def format_type(ev):
    if ev.get("measureRest"):
        return "measure-rest"
    t = ev.get("type")
    if t is None:
        return "-"
    return t + "." * int(ev.get("dots") or 0)


def parse_type(token, line_no=None, line_text=None):
    """``token`` -> ``(type_or_None, dots, measure_rest)``。"""
    if token == "measure-rest":
        return None, 0, True
    if token == "-":
        return None, 0, False
    m = re.match(r"^([A-Za-z0-9]+)(\.*)$", token)
    if not m:
        raise EvTextError("type の書式が不正: %r" % (token,), line_no, line_text)
    name = m.group(1).lower()
    dots = len(m.group(2))
    if name not in TYPE_DUR:
        raise EvTextError("未知の type: %r" % (token,), line_no, line_text)
    return name, dots, False


# --------------------------------------------------------------------------- tie

_TIE_EQ_RE = re.compile(r"^tie=(start|stop|stop\+start)$")
_TIE_PER_NOTE_RE = re.compile(r"^tie\(([^)]+)\)=(start|stop|stop\+start)$")


def format_tie(ev):
    """イベントの ``tie`` dict をトークン文字列にする（無ければ None）。"""
    tie = ev.get("tie") or {}
    if not tie:
        return None
    pitches = ev.get("pitches") or []
    if pitches and all(tie.get(p) == tie.get(pitches[0]) for p in pitches) \
            and set(tie) <= set(pitches) and tie.get(pitches[0]):
        return "tie=%s" % tie[pitches[0]]
    # 和音内で音符ごとに違う（既知の制約: 同名重複はどのみち区別できない）
    parts = ["tie(%s)=%s" % (p, k) for p, k in tie.items()]
    return ",".join(parts) if parts else None


def _format_tie_tokens(ev):
    tok = format_tie(ev)
    return [tok] if tok else []


def parse_tie_token(token, line_no=None, line_text=None):
    """``"tie=start"`` または ``"tie(P)=k,tie(Q)=k2"`` -> ``{pitch: kind}``（適用は呼び出し側）。

    ``tie=kind`` は「和音の全音に一律適用」を意味するので、戻り値は
    ``{None: kind}`` という特別な形にして呼び出し側で展開させる。
    """
    m = _TIE_EQ_RE.match(token)
    if m:
        return {None: m.group(1)}
    out = {}
    for piece in token.split(","):
        pm = _TIE_PER_NOTE_RE.match(piece)
        if not pm:
            raise EvTextError("tie の書式が不正: %r" % (token,), line_no, line_text)
        out[pm.group(1)] = pm.group(2)
    return out


# --------------------------------------------------------------------------- 1 行

_TOKEN_TUPLET_RE = re.compile(r"^\d+:\d+$")


def format_event(voice, ev):
    """1 イベント -> 1 行テキスト。"""
    tokens = ["v%s" % voice, "@%s" % ev["onset"],
              format_pitch_list(ev.get("pitches") or []), format_type(ev)]
    if ev.get("tuplet"):
        tokens.append(str(ev["tuplet"]))
    if ev.get("tupletNormal"):
        tokens.append("tupnorm=%s" % ev["tupletNormal"])
    if ev.get("grace"):
        tokens.append("grace")
    tokens.extend(_format_tie_tokens(ev))
    derived = None
    if ev.get("measureRest"):
        derived = None
    elif ev.get("type"):
        derived = duration_from_type(ev["type"], ev.get("dots") or 0, ev.get("tuplet"))
    actual = parse_frac(ev.get("dur") or 0)
    if derived is None or derived != actual:
        tokens.append("dur=%s" % ev.get("dur"))
    if ev.get("hidden"):
        tokens.append("hidden")
    return " ".join(tokens)


def parse_event_line(line, line_no=None):
    """1 行 -> ``(voice, event)``。構文エラーは :class:`EvTextError`。"""
    raw = line
    tokens = line.split()
    if len(tokens) < 4:
        raise EvTextError("トークンが足りません（v/@/pitches/type が必要）", line_no, raw)
    vtok, otok, ptok, ttok = tokens[0], tokens[1], tokens[2], tokens[3]
    if not vtok.startswith("v"):
        raise EvTextError("voice トークンは 'v...' で始まる必要があります: %r" % (vtok,),
                           line_no, raw)
    voice = vtok[1:]
    if not otok.startswith("@"):
        raise EvTextError("onset トークンは '@...' で始まる必要があります: %r" % (otok,),
                           line_no, raw)
    try:
        onset = parse_frac(otok[1:])
    except (ValueError, ZeroDivisionError):
        raise EvTextError("onset の分数が不正: %r" % (otok,), line_no, raw)
    pitches = parse_pitch_list(ptok, line_no, raw)
    ntype, dots, measure_rest = parse_type(ttok, line_no, raw)

    tuplet = None
    tuplet_normal = None
    grace = False
    hidden = False
    tie_raw = None
    dur_override = None
    for tok in tokens[4:]:
        if _TOKEN_TUPLET_RE.match(tok):
            tuplet = tok
        elif tok.startswith("tupnorm="):
            tuplet_normal = tok[len("tupnorm="):]
        elif tok == "grace":
            grace = True
        elif tok == "hidden":
            hidden = True
        elif tok.startswith("tie") and "=" in tok:
            tie_raw = parse_tie_token(tok, line_no, raw)
        elif tok.startswith("dur="):
            try:
                dur_override = parse_frac(tok[len("dur="):])
            except (ValueError, ZeroDivisionError):
                raise EvTextError("dur= の分数が不正: %r" % (tok,), line_no, raw)
        else:
            raise EvTextError("未知のトークン: %r" % (tok,), line_no, raw)

    if dur_override is not None:
        dur = dur_override
    elif measure_rest:
        raise EvTextError("measure-rest には dur=... が必要です", line_no, raw)
    elif ntype is None:
        raise EvTextError("type が '-' のときは dur=... が必要です", line_no, raw)
    else:
        dur = duration_from_type(ntype, dots, tuplet)
        if dur is None:
            raise EvTextError("音価を type/dots/tuplet から復元できません "
                               "(dur=... を付けてください)", line_no, raw)

    ev = {"onset": fmt_frac(onset), "dur": fmt_frac(dur), "type": ntype,
          "dots": dots, "pitches": pitches}
    if tie_raw is not None:
        if None in tie_raw:
            kind = tie_raw[None]
            if not pitches:
                raise EvTextError("休符に tie は付けられません", line_no, raw)
            ev["tie"] = dict((p, kind) for p in pitches)
        else:
            for p in tie_raw:
                if p not in pitches:
                    raise EvTextError("tie(%s) がこの行の音名にありません" % (p,),
                                       line_no, raw)
            ev["tie"] = tie_raw
    if tuplet:
        ev["tuplet"] = tuplet
        if tuplet_normal:
            ev["tupletNormal"] = tuplet_normal
    if grace:
        ev["grace"] = True
    if measure_rest:
        ev["measureRest"] = True
    if hidden:
        ev["hidden"] = True
    return voice, ev


# --------------------------------------------------------------------------- 全体

def voices_to_lines(voices):
    """CellContent の ``voices`` -> テキスト行のリスト（声部ごと、onset 昇順）。"""
    out = []
    for v in sorted(voices or {}, key=voice_sort_key):
        events = sorted(voices[v], key=lambda e: parse_frac(e["onset"]))
        for ev in events:
            out.append(format_event(v, ev))
    return out


def voices_to_text(voices):
    return "\n".join(voices_to_lines(voices))


def parse_events_text(text):
    """テキスト -> ``(voices, errors)``。``errors`` は文字列のリスト（空なら構文 OK）。

    空行・``#`` 始まりの行は無視する。1 行の失敗は他の行の解析を止めない
    （まとめてエラーを返し、再試行プロンプトに全部載せられるようにする）。
    """
    voices = {}
    errors = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            voice, ev = parse_event_line(line, line_no=i)
        except EvTextError as exc:
            errors.append(str(exc))
            continue
        voices.setdefault(voice, []).append(ev)
    for v in voices:
        voices[v].sort(key=lambda e: parse_frac(e["onset"]))
    return voices, errors


def validate_voices(voices, time_str=None):
    """``(hard_errors, warnings)``。

    hard_errors: onset が声部内の音価累積と一致しない（解析はできたが
    構造として辻褄が合わない = 再試行対象）。
    warnings: 拍子に対する過不足、連符の本数の疑い（再試行はしない）。
    """
    hard_errors = []
    warnings = []
    expected = None
    if time_str:
        beats, _, beat_type = str(time_str).partition("/")
        try:
            expected = Fraction(int(beats) * 4, int(beat_type))
        except (ValueError, ZeroDivisionError):
            expected = None
    for v in sorted(voices or {}, key=voice_sort_key):
        events = sorted(voices[v], key=lambda e: parse_frac(e["onset"]))
        cursor = Fraction(0)
        for ev in events:
            onset = parse_frac(ev["onset"])
            if not ev.get("grace") and onset != cursor:
                hard_errors.append(
                    "voice %s: onset %s が累積音価 %s と一致しません"
                    % (v, ev["onset"], fmt_frac(cursor)))
                cursor = onset
            if not ev.get("grace"):
                cursor += parse_frac(ev.get("dur") or 0)
        if expected is not None and cursor != expected:
            diff = cursor - expected
            warnings.append("voice %s: 合計 %s (期待 %s, 差 %s%s)"
                             % (v, fmt_frac(cursor), fmt_frac(expected),
                                "+" if diff > 0 else "", fmt_frac(diff)))
        # 連符のブラケットの本数を軽くチェック（厳密な入れ子検証はしない）
        i = 0
        while i < len(events):
            tup = events[i].get("tuplet")
            if not tup:
                i += 1
                continue
            j = i
            while j + 1 < len(events) and events[j + 1].get("tuplet") == tup:
                j += 1
            actual, _, _normal = tup.partition(":")
            try:
                n_actual = int(actual)
            except ValueError:
                n_actual = None
            run_len = j - i + 1
            if n_actual is not None and run_len != n_actual and run_len % n_actual != 0:
                warnings.append("voice %s: 連符 %s の本数が %d 個で %s と合わない疑い"
                                 % (v, tup, run_len, tup))
            i = j + 1
    return hard_errors, warnings


# --------------------------------------------------------------------------- CellContent 組み立て

def voices_to_content(attributes, mid_attributes, voices):
    return {
        "attributes": dict(attributes or {}),
        "midAttributes": list(mid_attributes or []),
        "voices": dict((v, list(evs)) for v, evs in (voices or {}).items()),
    }


# --------------------------------------------------------------------------- 差分（マーク合成・採点の共通関数）

DIFF_EQUAL = 0
DIFF_SHIFT = 1
DIFF_SAME_PITCH = 2
DIFF_SAME_ONSET_DUR = 3
DIFF_SAME_ONSET = 4
DIFF_OTHER = 6
DIFF_INSERT = 4
DIFF_DELETE = 4


def _diff_key(ev):
    tie = ev.get("tie") or {}
    pitches = tuple(ev.get("pitches") or [])
    tie_norm = tuple(sorted((p, k) for p, k in tie.items() if p in pitches))
    return (str(ev.get("onset")), fmt_frac(parse_frac(ev.get("dur") or 0)),
            tuple(sorted(pitches)), tie_norm, ev.get("tuplet"), bool(ev.get("grace")))


def _diff_pair_cost(a, b):
    ka, kb = _diff_key(a), _diff_key(b)
    if ka == kb:
        return DIFF_EQUAL
    same_pitch = ka[2] == kb[2]
    same_onset = ka[0] == kb[0]
    same_dur = ka[1] == kb[1]
    if same_pitch and ka[1:] == kb[1:]:
        return DIFF_SHIFT
    if same_pitch:
        return DIFF_SAME_PITCH
    if same_onset and same_dur:
        return DIFF_SAME_ONSET_DUR
    if same_onset:
        return DIFF_SAME_ONSET
    return DIFF_OTHER


def align_for_diff(old_events, new_events):
    """2 つのイベント列を「鳴る音」の同値性で突き合わせる（``review.convert.align_events``
    と同じ DP だが、``type``/``tupletNormal``/``measureRest``/``hidden`` の表記揺れを
    同値とみなすコスト関数を使う点だけが違う）。"""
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
                c = _diff_pair_cost(old_events[i], new_events[j])
                if cur + c < dp[i + 1][j + 1]:
                    dp[i + 1][j + 1] = cur + c
                    back[i + 1][j + 1] = ("eq" if c == DIFF_EQUAL else "mod", c)
            if i < n and cur + DIFF_DELETE < dp[i + 1][j]:
                dp[i + 1][j] = cur + DIFF_DELETE
                back[i + 1][j] = ("del", DIFF_DELETE)
            if j < m and cur + DIFF_INSERT < dp[i][j + 1]:
                dp[i][j + 1] = cur + DIFF_INSERT
                back[i][j + 1] = ("ins", DIFF_INSERT)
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


def _pitch_step_octaves(pitches):
    out = []
    for p in pitches:
        try:
            step, _alter, octave = parse_pitch(p)
            out.append((step, octave))
        except ValueError:
            out.append((p, None))
    return sorted(out)


def classify_change(old_ev, new_ev):
    """(旧イベント, 新イベント) -> category（仕様 §4.2 の語彙）。どちらかは None 可
    （挿入/削除）。"""
    if old_ev is None:
        return "note-missing"   # ベースに無い音符を提案が持つ = ベースが見落としている
    if new_ev is None:
        return "note-extra"     # ベースにあるが提案には無い = ベースの余分
    old_pitches = old_ev.get("pitches") or []
    new_pitches = new_ev.get("pitches") or []
    if bool(old_pitches) != bool(new_pitches):
        return "rest"
    if sorted(old_pitches) != sorted(new_pitches):
        if _pitch_step_octaves(old_pitches) == _pitch_step_octaves(new_pitches):
            return "accidental"
        return "pitch"
    if (old_ev.get("tie") or {}) != (new_ev.get("tie") or {}):
        return "tie"
    if old_ev.get("tuplet") != new_ev.get("tuplet"):
        return "tuplet"
    if int(old_ev.get("dots") or 0) != int(new_ev.get("dots") or 0):
        return "dot"
    old_dur = parse_frac(old_ev.get("dur") or 0)
    new_dur = parse_frac(new_ev.get("dur") or 0)
    if old_dur != new_dur:
        return "duration"
    if bool(old_ev.get("grace")) != bool(new_ev.get("grace")):
        return "other"
    if parse_frac(old_ev.get("onset")) != parse_frac(new_ev.get("onset")):
        return "duration"
    return "other"


def diff_voice(old_events, new_events):
    """1 声部の差分。``[{'op','old','new','category'}, ...]``（'eq' は含めない）。"""
    ops = align_for_diff(old_events, new_events)
    changes = []
    for op, oi, nj, _cost in ops:
        if op == "eq":
            continue
        old_ev = old_events[oi] if oi is not None else None
        new_ev = new_events[nj] if nj is not None else None
        changes.append({"op": op, "old": old_ev, "new": new_ev,
                         "category": classify_change(old_ev, new_ev)})
    return changes


def diff_cell_content(old_content, new_content):
    """CellContent 同士の差分。``{voice: [change, ...]}``（差の無い声部は含めない）。

    比較するのは onset・音価・音高集合・タイ・grace・連符だけ（``type`` の表記揺れ・
    ``measureRest``/``hidden`` フラグは鳴る音に関係しないので無視する）。
    """
    old_voices = (old_content or {}).get("voices") or {}
    new_voices = (new_content or {}).get("voices") or {}
    out = {}
    for v in sorted(set(old_voices) | set(new_voices), key=voice_sort_key):
        olds = sorted(old_voices.get(v) or [], key=lambda e: parse_frac(e["onset"]))
        news = sorted(new_voices.get(v) or [], key=lambda e: parse_frac(e["onset"]))
        changes = diff_voice(olds, news)
        if changes:
            out[v] = changes
    return out


def cells_equal(old_content, new_content):
    """2 つの CellContent が「鳴る音」として同じかどうか。"""
    return not diff_cell_content(old_content, new_content)
