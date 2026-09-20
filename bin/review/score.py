#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/score.py -- AI 校正レビューツールの楽譜モデル（MusicXML の読み取り側）。

Python 3.8 / stdlib のみ。イベント列・有効状態・拍の過不足の意味論は
``bin/dump_mxl.py`` と同じ（p1-4 の検証で実績がある読み方）。

使い方::

    import sys, os
    sys.path.insert(0, '<repo>/bin')
    from review.score import Score

    sc = Score.load('output-run3-p1-4/korngold_quartet.musicxml')
    sc.part_ids                 # ['P1', 'P2', 'P3', 'P4']（文書順）
    sc.part_names               # {'P1': 'Voice', ...}
    sc.measure_count('P1')      # 65
    sc.measure('P1', 7)         # <measure> の ET.Element（idx は文書順 0 始まり）
    sc.cell_content('P3', 7)    # 仕様 §4.3 の CellContent（dict）
    sc.cell_hash('P3', 7)       # 正規化 XML の sha1（16 進文字列）
    sc.fill_status('P2', 5)     # {'status': 'UNDERFULL', 'expected': '3', 'actual': '23/8'}
    sc.layout_breaks()          # 先頭パート基準の段・ページ区切り（idx 順のリスト）

補助（適用エンジン・抜粋生成が使う）::

    sc.state_before(pid, idx)   # 小節に入る直前の有効状態
    sc.state_at0(pid, idx)      # onset 0 時点（先頭 <attributes> 適用後）の有効状態
    sc.state_after(pid, idx)    # 小節末の有効状態
    sc.mid_attributes(pid, idx) # 小節途中の attributes 変更
    serialize_tree(tree)        # XML 宣言と DOCTYPE を保って直列化
"""

import copy
import hashlib
import io
import os
import re
import xml.etree.ElementTree as ET
from fractions import Fraction

# --------------------------------------------------------------------------- 定数

#: ハッシュの正規化で落とすレイアウト専用の属性（docs/specs/review-data-marks.md §3）
LAYOUT_ATTRS = ("default-x", "default-y", "relative-x", "relative-y", "width")

#: ハッシュの正規化で ``<measure>`` 自身からだけ落とす属性。
#: ``number`` はセルの「内容」ではなく「ラベル」。freeze の番号振り直しで
#: 内容の変わっていないセルまで期限切れにしないために外す（``implicit`` は残す）。
#: 子孫の ``number``（``<beam>`` ``<slur>`` ``<tuplet>`` ``<clef>`` ``<lyric>`` など）は
#: 意味を持つので残す。
MEASURE_LABEL_ATTRS = ("number",)

#: ハッシュの正規化で落とすレイアウト専用の要素
LAYOUT_TAGS = ("print",)

#: 有効状態のフィールド
STATE_FIELDS = ("divisions", "key", "time", "timeSymbol", "clef")

#: <attributes> の子要素の並び（MusicXML の規定順の抜粋）
ATTRIBUTES_ORDER = (
    "divisions", "key", "time", "staves", "part-symbol", "instruments",
    "clef", "staff-details", "transpose", "for-part", "directive", "measure-style",
)

ALTER_TO_ACC = {
    -2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp",
}

#: 調号 fifths -> 変化する音名（順に）
SHARP_ORDER = ["F", "C", "G", "D", "A", "E", "B"]
FLAT_ORDER = ["B", "E", "A", "D", "G", "C", "F"]


# --------------------------------------------------------------------------- 分数

def fmt_frac(value):
    """Fraction/int を 4 分音符単位の分数文字列にする（``"3/2"`` / ``"3"``）。"""
    fr = Fraction(value)
    if fr.denominator == 1:
        return str(fr.numerator)
    return "%d/%d" % (fr.numerator, fr.denominator)


def parse_frac(text):
    """``"3/2"`` / ``"3"`` / 数値 を Fraction にする。"""
    if isinstance(text, Fraction):
        return text
    if isinstance(text, int):
        return Fraction(text)
    if isinstance(text, float):
        return Fraction(text).limit_denominator(10 ** 6)
    return Fraction(str(text).strip())


def voice_sort_key(v):
    try:
        return (0, int(v))
    except (TypeError, ValueError):
        return (1, str(v))


# --------------------------------------------------------------------------- 音高

_PITCH_RE = re.compile(r"^([A-Ga-g])(#*|b*|x*)(-?\d+)$")


def format_pitch(step, alter, octave):
    """``('E', -1, 3)`` -> ``'Eb3'``。alter は int/str/None。"""
    a = 0
    if alter not in (None, ""):
        try:
            a = int(round(float(alter)))
        except (TypeError, ValueError):
            a = 0
    acc = "#" * a if a > 0 else "b" * (-a)
    return "%s%s%s" % (step, acc, octave)


def parse_pitch(name):
    """``'Eb3'`` -> ``('E', -1, 3)``。不正な文字列は ValueError。"""
    m = _PITCH_RE.match(str(name).strip())
    if not m:
        raise ValueError("bad pitch name: %r" % (name,))
    step = m.group(1).upper()
    acc = m.group(2)
    octave = int(m.group(3))
    if acc.startswith("#"):
        alter = len(acc)
    elif acc.startswith("b"):
        alter = -len(acc)
    elif acc.startswith("x"):
        alter = 2 * len(acc)
    else:
        alter = 0
    return step, alter, octave


def key_alters(fifths):
    """調号 fifths -> {step: alter}（変化しない音名は入らない）。"""
    out = {}
    if not fifths:
        return out
    if fifths > 0:
        for s in SHARP_ORDER[: min(7, fifths)]:
            out[s] = 1
    else:
        for s in FLAT_ORDER[: min(7, -fifths)]:
            out[s] = -1
    return out


# --------------------------------------------------------------------------- 直列化

def _escape_text(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attr(s):
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = s.replace('"', "&quot;")
    return s.replace("\r", "&#13;").replace("\n", "&#10;").replace("\t", "&#09;")


def _write_el(el, out, sort_attrs):
    tag = el.tag
    if tag is ET.Comment:
        out.append("<!--%s-->" % (el.text or ""))
        return
    if tag is ET.ProcessingInstruction:
        out.append("<?%s?>" % (el.text or ""))
        return
    keys = list(el.attrib)
    if sort_attrs:
        keys.sort()
    attrs = "".join(' %s="%s"' % (k, _escape_attr(el.attrib[k])) for k in keys)
    kids = list(el)
    text = el.text
    if not kids and not text:
        # Audiveris/ProxyMusic の出力に合わせる: 属性なし -> <tag/>、属性あり -> <tag ...></tag>
        if keys:
            out.append("<%s%s></%s>" % (tag, attrs, tag))
        else:
            out.append("<%s%s/>" % (tag, attrs))
        return
    out.append("<%s%s>" % (tag, attrs))
    if text:
        out.append(_escape_text(text))
    for child in kids:
        _write_el(child, out, sort_attrs)
        if child.tail:
            out.append(_escape_text(child.tail))
    out.append("</%s>" % tag)


def serialize_element(el, sort_attrs=False):
    """1 要素を文字列にする（``ET.tostring`` より原文に忠実な整形）。"""
    out = []
    _write_el(el, out, sort_attrs)
    return "".join(out)


DEFAULT_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0.3 Partwise//EN"'
    ' "http://www.musicxml.org/dtds/partwise.dtd">\n'
)


def serialize_tree(tree, header=None, tail=None):
    """ElementTree を、XML 宣言と DOCTYPE を保ったまま文字列にする。

    ``header`` を省くと ``tree.review_header``（:func:`read_document` が付ける）を使い、
    それも無ければ MusicXML 4.0.3 partwise の既定ヘッダを使う。
    """
    root = tree.getroot() if hasattr(tree, "getroot") else tree
    if header is None:
        header = getattr(tree, "review_header", None)
    if header is None:
        header = DEFAULT_HEADER
    if tail is None:
        tail = getattr(tree, "review_tail", None)
    if tail is None:
        tail = "\n"
    return header + serialize_element(root) + tail


def write_tree_atomic(path, tree, header=None, tail=None):
    """一時ファイルに書いてから rename（原子的な上書き）。"""
    text = serialize_tree(tree, header=header, tail=tail)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def read_document(path):
    """MusicXML（非圧縮）を読み、(tree, header, tail) を返す。

    header は root 要素の手前（XML 宣言・DOCTYPE・コメント）、tail は root の後ろ。
    コメントも木に残す（``insert_comments=True``）ので、書き戻しても消えない。
    """
    with io.open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    parser.feed(raw)
    root = parser.close()
    tree = ET.ElementTree(root)
    start = raw.find("<" + root.tag)
    header = raw[:start] if start > 0 else ""
    end = raw.rfind("</" + root.tag + ">")
    tail = raw[end + len(root.tag) + 3:] if end >= 0 else "\n"
    tree.review_header = header
    tree.review_tail = tail
    return tree, header, tail


# --------------------------------------------------------------------------- ハッシュ

def canonical_measure_element(measure):
    """ハッシュ用に正規化した ``<measure>`` の複製を返す。

    正規化の定義（docs/specs/review-data-marks.md §4 と同一）:

    1. 空白だけの ``text`` / ``tail`` を落とす（インデントを無視する）
    2. レイアウト専用の要素 ``<print>`` を（子孫も含めて）落とす
    3. レイアウト専用の属性 ``default-x`` ``default-y`` ``relative-x``
       ``relative-y`` ``width`` を落とす
    4. ``<measure>`` 自身の ``number`` 属性を落とす（ラベルであって内容ではない。
       freeze の番号振り直しで、内容の変わっていないセルの提案まで期限切れに
       しないため）。``implicit`` は残す。子孫の ``number`` も残す
    5. コメントを落とす
    6. 直列化時に属性を名前順に並べる

    音・``<attributes>``・``<direction>``・``<slur>`` などの変化は必ずハッシュに出る。
    見た目だけの変化（インデント・座標・``<print>``・小節番号）は出ない。
    """
    el = copy.deepcopy(measure)
    for a in LAYOUT_ATTRS + MEASURE_LABEL_ATTRS:
        if a in el.attrib:
            del el.attrib[a]
    _strip_canonical(el)
    return el


def _strip_canonical(el):
    for child in list(el):
        if child.tag in LAYOUT_TAGS or child.tag is ET.Comment \
                or child.tag is ET.ProcessingInstruction:
            el.remove(child)
        else:
            _strip_canonical(child)
    for a in LAYOUT_ATTRS:
        if a in el.attrib:
            del el.attrib[a]
    if el.text is not None and not el.text.strip():
        el.text = None
    if el.tail is not None and not el.tail.strip():
        el.tail = None


def canonical_measure_xml(measure):
    """``<measure>`` の正規化直列化（ハッシュの入力そのもの）。"""
    return serialize_element(canonical_measure_element(measure), sort_attrs=True)


def measure_hash(measure):
    """``<measure>`` の正規化直列化の sha1（16 進 40 文字）。"""
    return hashlib.sha1(canonical_measure_xml(measure).encode("utf-8")).hexdigest()


def canonical_score_xml(root):
    """スコア全体の正規化直列化（apply の「正規化一致」判定用）。"""
    el = copy.deepcopy(root)
    _strip_canonical(el)
    return serialize_element(el, sort_attrs=True)


# --------------------------------------------------------------------------- 有効状態

def initial_state():
    return {"divisions": None, "key": None, "time": None,
            "timeSymbol": None, "clef": None}


def clef_string(clef_el):
    """``<clef>`` -> ``'G2'`` / ``'C3'`` / ``'F4'``。

    ``<clef-octave-change>`` があれば ``'G2(-1)'`` の形で付ける。
    ``<line>`` の無い記号（percussion 等）は sign だけ。
    """
    sign = clef_el.findtext("sign")
    if sign is None:
        return None
    line = clef_el.findtext("line")
    oct_change = clef_el.findtext("clef-octave-change")
    s = sign + (line or "")
    if oct_change not in (None, "", "0"):
        s += "(%s)" % oct_change
    return s


_CLEF_RE = re.compile(r"^([A-Za-z]+)(\d*)(?:\((-?\d+)\))?$")


def clef_element(clef_str, number=None):
    """``'G2'`` -> ``<clef><sign>G</sign><line>2</line></clef>``。"""
    m = _CLEF_RE.match(str(clef_str).strip())
    if not m:
        raise ValueError("bad clef string: %r" % (clef_str,))
    el = ET.Element("clef")
    if number:
        el.set("number", str(number))
    ET.SubElement(el, "sign").text = m.group(1)
    if m.group(2):
        ET.SubElement(el, "line").text = m.group(2)
    if m.group(3):
        ET.SubElement(el, "clef-octave-change").text = m.group(3)
    return el


def time_element(time_str, symbol=None):
    """``'3/4'`` -> ``<time><beats>3</beats><beat-type>4</beat-type></time>``。"""
    beats, _, beat_type = str(time_str).partition("/")
    el = ET.Element("time")
    if symbol:
        el.set("symbol", symbol)
    ET.SubElement(el, "beats").text = beats.strip()
    ET.SubElement(el, "beat-type").text = beat_type.strip()
    return el


def key_element(fifths):
    el = ET.Element("key")
    ET.SubElement(el, "fifths").text = str(int(fifths))
    return el


def state_element(field, state):
    """有効状態の 1 フィールドを ``<attributes>`` の子要素にする。"""
    if field == "divisions":
        el = ET.Element("divisions")
        el.text = str(state["divisions"])
        return el
    if field == "key":
        return key_element(state["key"])
    if field == "time":
        return time_element(state["time"], state.get("timeSymbol"))
    if field == "clef":
        return clef_element(state["clef"])
    raise ValueError(field)


def state_diff_fields(prev, desired):
    """``desired`` のうち ``prev`` と違うフィールド名を、出力順で返す。

    ``desired`` が None のフィールドは「引き継ぎ」とみなして出さない。
    time と timeSymbol は 1 つの ``<time>`` として扱う。
    """
    out = []
    for field in ("divisions", "key", "time", "clef"):
        want = desired.get(field)
        if want is None:
            continue
        if field == "time":
            if (prev.get("time"), prev.get("timeSymbol")) != \
                    (want, desired.get("timeSymbol")):
                out.append(field)
        elif prev.get(field) != want:
            out.append(field)
    return out


def apply_mid_attributes(state, mid):
    """``midAttributes`` を有効状態に畳み込む（新しい dict を返す）。"""
    out = dict(state)
    for entry in mid or []:
        for field in STATE_FIELDS:
            if field in entry and entry[field] is not None:
                out[field] = entry[field]
        if "time" in entry:
            out["timeSymbol"] = entry.get("timeSymbol")
    return out


# --------------------------------------------------------------------------- 小節の走査

def _note_pitch(note):
    if note.find("rest") is not None:
        return None
    p = note.find("pitch")
    if p is None:
        return "?"
    return format_pitch(p.findtext("step", "?"), p.findtext("alter"),
                        p.findtext("octave", "?"))


def _note_ties(note):
    kinds = [t.get("type") for t in note.findall("tie") if t.get("type")]
    if not kinds:
        return None
    if "stop" in kinds and "start" in kinds:
        return "stop+start"
    return kinds[0]


def _tuplet_of(note):
    tm = note.find("time-modification")
    if tm is None:
        return None, None
    a = tm.findtext("actual-notes")
    n = tm.findtext("normal-notes")
    if a is None or n is None:
        return None, None
    return "%s:%s" % (a, n), tm.findtext("normal-type")


def scan_measure(measure, state):
    """1 小節を走査して、イベント列・有効状態・拍の過不足を返す。

    ``state`` は「小節に入る直前」の有効状態（:func:`initial_state` の形）で、
    呼び出し後は「小節末」の状態に更新される（dump_mxl.py と同じ持ち回し）。

    返り値の dict:
        ``before``  小節に入る直前の状態（入力の複製）
        ``at0``     onset 0 時点（先頭 <attributes> 適用後）の状態
        ``after``   小節末の状態
        ``mid``     小節途中の attributes 変更 [{'onset': '2', 'clef': 'G2'}, ...]
        ``groups``  [{'voice','onset','event','notes':[Element..],'pos':int}, ...]
        ``voices``  CellContent の voices（voice -> イベント列）
        ``fill``    {'status','expected','actual'}
    """
    before = dict(state)
    at0 = None
    mid = []
    cur = Fraction(0)
    last_onset = Fraction(0)
    groups = []
    voice_totals = {}
    seen_music = False

    for pos, child in enumerate(list(measure)):
        tag = child.tag
        if tag == "attributes":
            changed = {}
            d = child.findtext("divisions")
            if d:
                state["divisions"] = int(d)
                changed["divisions"] = state["divisions"]
            k = child.find("key")
            if k is not None and k.findtext("fifths") is not None:
                state["key"] = int(k.findtext("fifths"))
                changed["key"] = state["key"]
            t = child.find("time")
            if t is not None:
                beats = t.findtext("beats")
                bt = t.findtext("beat-type")
                if beats is not None and bt is not None:
                    state["time"] = "%s/%s" % (beats.strip(), bt.strip())
                    state["timeSymbol"] = t.get("symbol")
                    changed["time"] = state["time"]
                    changed["timeSymbol"] = state["timeSymbol"]
            c = child.find("clef")
            if c is not None:
                cs = clef_string(c)
                if cs:
                    state["clef"] = cs
                    changed["clef"] = cs
            if seen_music:
                if changed:
                    # index = この <attributes> より前にある音符グループの数。
                    # onset だけでは位置が決まらない（小節末の backup 後など）ので
                    # 位置のヒントとして持つ（CellContent の任意フィールド）。
                    entry = {"onset": fmt_frac(cur), "index": len(groups)}
                    entry.update(changed)
                    mid.append(entry)
            continue
        if tag in ("note", "backup", "forward"):
            if not seen_music:
                seen_music = True
                at0 = dict(state)
        if tag == "backup":
            d = child.findtext("duration")
            if d and state["divisions"]:
                cur -= Fraction(int(d), state["divisions"])
            continue
        if tag == "forward":
            d = child.findtext("duration")
            if d and state["divisions"]:
                cur += Fraction(int(d), state["divisions"])
            continue
        if tag != "note":
            continue

        divisions = state["divisions"] or 1
        is_chord = child.find("chord") is not None
        is_grace = child.find("grace") is not None
        dur_el = child.find("duration")
        dur = Fraction(int(dur_el.text), divisions) \
            if dur_el is not None and dur_el.text else Fraction(0)
        voice = child.findtext("voice") or "1"

        if is_chord:
            onset = last_onset
        else:
            onset = cur
            last_onset = onset

        pitch = _note_pitch(child)
        tie = _note_ties(child)

        if is_chord and groups and groups[-1]["voice"] == voice \
                and groups[-1]["onset"] == onset:
            g = groups[-1]
            g["notes"].append(child)
            ev = g["event"]
            ev["pitches"].append(pitch if pitch is not None else "?")
            if tie:
                ev.setdefault("tie", {})[pitch if pitch is not None else "?"] = tie
        else:
            rest = child.find("rest")
            ntype = child.findtext("type")
            ev = {
                "onset": fmt_frac(onset),
                "dur": fmt_frac(dur),
                "type": ntype,
                "dots": len(child.findall("dot")),
                "pitches": [] if pitch is None else [pitch],
            }
            if tie:
                ev["tie"] = {pitch if pitch is not None else "?": tie}
            tup, tup_normal = _tuplet_of(child)
            if tup:
                ev["tuplet"] = tup
                if tup_normal:
                    ev["tupletNormal"] = tup_normal
            if is_grace:
                ev["grace"] = True
            if rest is not None and rest.get("measure") == "yes":
                ev["measureRest"] = True
            if child.get("print-object") == "no":
                ev["hidden"] = True
            groups.append({"voice": voice, "onset": onset, "event": ev,
                           "notes": [child], "pos": pos})

        if not is_chord and not is_grace:
            voice_totals[voice] = voice_totals.get(voice, Fraction(0)) + dur
        if not is_chord:
            cur += dur

    if at0 is None:
        at0 = dict(state)

    voices = {}
    for g in groups:
        voices.setdefault(g["voice"], []).append(g["event"])
    for evs in voices.values():
        evs.sort(key=lambda e: parse_frac(e["onset"]))

    fill = _fill_status(voice_totals, at0.get("time"))
    return {
        "before": before,
        "at0": at0,
        "after": dict(state),
        "mid": mid,
        "groups": groups,
        "voices": voices,
        "fill": fill,
    }


def _fill_status(voice_totals, time_str):
    expected = None
    if time_str:
        beats, _, bt = time_str.partition("/")
        try:
            expected = Fraction(int(beats) * 4, int(bt))
        except (ValueError, ZeroDivisionError):
            expected = None
    if expected is None:
        totals = list(voice_totals.values()) or [Fraction(0)]
        return {"status": "UNKNOWN", "expected": None, "actual": fmt_frac(max(totals))}
    if not voice_totals:
        return {"status": "UNDERFULL", "expected": fmt_frac(expected), "actual": "0"}
    over = [(t, v) for v, t in voice_totals.items() if t > expected]
    under = [(t, v) for v, t in voice_totals.items() if t < expected]
    if over:
        actual = max(t for t, _ in over)
        status = "OVERFULL"
    elif under:
        actual = min(t for t, _ in under)
        status = "UNDERFULL"
    else:
        actual = expected
        status = "OK"
    return {"status": status, "expected": fmt_frac(expected), "actual": fmt_frac(actual)}


# --------------------------------------------------------------------------- Score

class Score(object):
    """MusicXML（score-partwise、非圧縮）の読み取りモデル。"""

    def __init__(self, tree, path=None, header=None, tail=None):
        self.tree = tree
        self.root = tree.getroot() if hasattr(tree, "getroot") else tree
        self.path = path
        self.header = header if header is not None \
            else getattr(tree, "review_header", DEFAULT_HEADER)
        self.tail = tail if tail is not None else getattr(tree, "review_tail", "\n")
        self._cache = None
        self._reindex()

    # -- 生成 ---------------------------------------------------------------
    @classmethod
    def load(cls, path):
        """MusicXML（非圧縮）を読む。"""
        tree, header, tail = read_document(path)
        return cls(tree, path=path, header=header, tail=tail)

    @classmethod
    def from_tree(cls, tree, header=None, tail=None, path=None):
        if not hasattr(tree, "getroot"):
            tree = ET.ElementTree(tree)
        return cls(tree, path=path, header=header, tail=tail)

    @classmethod
    def from_string(cls, text, path=None):
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        parser.feed(text)
        root = parser.close()
        tree = ET.ElementTree(root)
        start = text.find("<" + root.tag)
        return cls(tree, path=path, header=text[:start] if start > 0 else "")

    # -- 構造 ---------------------------------------------------------------
    def _reindex(self):
        self._part_els = {}
        self.part_ids = []
        self.part_names = {}
        part_list = self.root.find("part-list")
        names = {}
        if part_list is not None:
            for sp in part_list.findall("score-part"):
                pid = sp.get("id")
                nm = sp.findtext("part-name")
                names[pid] = nm.strip() if nm and nm.strip() else pid
        for part in self.root.findall("part"):
            pid = part.get("id")
            self.part_ids.append(pid)
            self._part_els[pid] = part
            self.part_names[pid] = names.get(pid, pid)
        self._cache = {}

    def invalidate(self):
        """木を直接いじった後に呼ぶ（キャッシュを捨てる）。"""
        self._reindex()

    def part_element(self, part_id):
        return self._part_els[part_id]

    def measures(self, part_id):
        return self._scan(part_id)["measures"]

    def measure_count(self, part_id):
        return len(self._scan(part_id)["measures"])

    def measure(self, part_id, idx):
        """idx（文書順 0 始まり）の ``<measure>`` 要素。"""
        return self._scan(part_id)["measures"][idx]

    def _scan(self, part_id):
        rec = self._cache.get(part_id)
        if rec is not None:
            return rec
        part = self._part_els[part_id]
        measures = part.findall("measure")
        state = initial_state()
        records = []
        for m in measures:
            records.append(scan_measure(m, state))
        rec = {"measures": measures, "records": records}
        self._cache[part_id] = rec
        return rec

    def record(self, part_id, idx):
        return self._scan(part_id)["records"][idx]

    # -- セル ---------------------------------------------------------------
    def cell_content(self, part_id, idx):
        """仕様 §4.3 の CellContent（dict）を返す。"""
        r = self.record(part_id, idx)
        at0 = r["at0"]
        return {
            "attributes": {
                "time": at0.get("time"),
                "timeSymbol": at0.get("timeSymbol"),
                "key": at0.get("key"),
                "clef": at0.get("clef"),
            },
            "midAttributes": copy.deepcopy(r["mid"]),
            "voices": copy.deepcopy(r["voices"]),
        }

    def cell_hash(self, part_id, idx):
        """セルの正規化 XML の sha1（16 進）。"""
        return measure_hash(self.measure(part_id, idx))

    def fill_status(self, part_id, idx):
        """拍の過不足。``{'status','expected','actual'}``（4 分音符単位の分数文字列）。"""
        return dict(self.record(part_id, idx)["fill"])

    # -- 有効状態 -----------------------------------------------------------
    def state_before(self, part_id, idx):
        return dict(self.record(part_id, idx)["before"])

    def state_at0(self, part_id, idx):
        return dict(self.record(part_id, idx)["at0"])

    def state_after(self, part_id, idx):
        return dict(self.record(part_id, idx)["after"])

    def mid_attributes(self, part_id, idx):
        return copy.deepcopy(self.record(part_id, idx)["mid"])

    def divisions_at(self, part_id, idx):
        return self.record(part_id, idx)["at0"].get("divisions")

    # -- レイアウト ---------------------------------------------------------
    def layout_breaks(self):
        """先頭パート基準の段・ページ区切り（idx 順）。"""
        out = []
        if not self.part_ids:
            return out
        for m in self.measures(self.part_ids[0]):
            pr = m.find("print")
            width = m.get("width")
            try:
                width = float(width) if width is not None else None
            except ValueError:
                width = None
            out.append({
                "newSystem": pr is not None and pr.get("new-system") == "yes",
                "newPage": pr is not None and pr.get("new-page") == "yes",
                "width": width,
                "number": m.get("number"),
                "implicit": m.get("implicit") == "yes",
            })
        return out

    # -- 直列化 -------------------------------------------------------------
    def to_string(self):
        return serialize_tree(self.tree, header=self.header, tail=self.tail)
