#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/excerpt.py -- 段・小節の抜粋を「単独で描画できる MusicXML」にする。

Python 3.8 / stdlib のみ。仕様 §5 / §7。

先頭小節に「その時点で有効な divisions / 調号 / 拍子 / 音部記号」を
divisions -> key -> time -> clef の順に合成し、元の先頭 ``<attributes>`` は除去する
（合成しないと OSMD はハ長調・4/4・ト音記号で描いてしまう）。

使い方::

    from review.excerpt import excerpt
    xml = excerpt(score, ['P1', 'P2'], 5, 8, clean=True,
                  part_names=['Vn1', 'Vn2'])

``clean=True`` は OSMD に渡す前の下ごしらえ: ``default-x`` / ``default-y`` /
``relative-x`` / ``relative-y`` を剥がし、``<lyric>``（Audiveris はページ下端の文字を
歌詞として音符に付ける）・``<harmony>``・``<figured-bass>``・``<direction>`` を落とす。
``<print>`` は抜粋では常に落とす（元のページ割りを持ち込まないため）。
"""

import copy
import xml.etree.ElementTree as ET

from .convert import indent_subtree, rewrite_leading_attributes
from .score import Score, serialize_element

EXCERPT_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN"'
    ' "http://www.musicxml.org/dtds/partwise.dtd">\n'
)

#: clean=True で剥がす属性（``width`` は元のページ割りの名残）
CLEAN_ATTRS = ("default-x", "default-y", "relative-x", "relative-y", "width")

#: clean=True で落とす要素
CLEAN_TAGS = ("lyric", "harmony", "figured-bass", "direction", "sound")


def as_score(source):
    """Score / ElementTree / Element / パス文字列 を Score にする。"""
    if isinstance(source, Score):
        return source
    if isinstance(source, str):
        return Score.load(source)
    if hasattr(source, "getroot"):
        return Score.from_tree(source)
    return Score.from_tree(ET.ElementTree(source))


def _strip_prints(measure):
    for child in list(measure):
        if child.tag == "print":
            measure.remove(child)


def clean_measure(measure):
    """OSMD 向けの下ごしらえ（``clean=True`` のときに掛ける）。"""
    for parent in measure.iter():
        for child in list(parent):
            if child.tag in CLEAN_TAGS:
                parent.remove(child)
    for node in measure.iter():
        for a in CLEAN_ATTRS:
            if a in node.attrib:
                del node.attrib[a]
    return measure


def excerpt(score_or_tree, parts, idx_from, idx_to, clean=False, part_names=None,
            version="4.0"):
    """単独で描画できる ``score-partwise`` の文字列を返す。

    ``parts``      パート id のリスト（文書順でなくても良い。並べた順に出す）
    ``idx_from`` / ``idx_to``  文書順 idx（両端含む）
    ``clean``      True で ``<lyric>`` 等を除去（上の docstring 参照）
    ``part_names`` ``<part-name>`` の差し替え。リスト（``parts`` と同じ並び）か dict
    """
    sc = as_score(score_or_tree)
    names = {}
    if isinstance(part_names, dict):
        names = dict(part_names)
    elif part_names:
        for pid, nm in zip(parts, part_names):
            names[pid] = nm

    root = ET.Element("score-partwise")
    root.set("version", version)
    part_list = ET.SubElement(root, "part-list")
    for pid in parts:
        sp = ET.SubElement(part_list, "score-part")
        sp.set("id", pid)
        ET.SubElement(sp, "part-name").text = \
            names.get(pid, sc.part_names.get(pid, pid))

    for pid in parts:
        pe = ET.SubElement(root, "part")
        pe.set("id", pid)
        state = sc.state_at0(pid, idx_from)
        last = min(idx_to, sc.measure_count(pid) - 1)
        for i in range(idx_from, last + 1):
            m = copy.deepcopy(sc.measure(pid, i))
            m.tail = None
            _strip_prints(m)
            if clean:
                clean_measure(m)
            if i == idx_from:
                fields = [f for f in ("divisions", "key", "time", "clef")
                          if state.get(f) is not None]
                rewrite_leading_attributes(m, state, fields)
            pe.append(m)

    indent_subtree(root, "\n")
    return EXCERPT_HEADER + serialize_element(root) + "\n"


def standalone_measure(score_or_tree, part_id, idx, clean=False, part_name=None):
    """1 セルだけの抜粋（UI の 1 小節プレビュー用）。"""
    return excerpt(score_or_tree, [part_id], idx, idx, clean=clean,
                   part_names=[part_name] if part_name else None)
