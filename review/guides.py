#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/guides.py -- 音名の目盛り付き切り抜きを生成する（review-tool.md §6）。

Python 3.8 / stdlib のみ。画素の加工は ImageMagick の ``magick``（``REVIEW_MAGICK_BIN`` > PATH）に委譲する
（PIL は使わない。``review/crops.py`` と同じ流儀）。

``cells.json`` の ``staffLines``（そのセルの x 範囲での 5 本の五線の y、線形補間済み）から
五線の線・間の位置（+ 加線 上下 3 本分、``review/crops.py`` のセル切り抜きの縦マージンが
ちょうど 3 interline なので、その範囲と過不足なく一致する）を求め、呼び出し側が渡す
``Score``（ベース XML）から読んだそのセルの音部記号（小節頭の有効 clef と
``midAttributes``）で音名を計算し、既存の ``crops/ai/cell-{idx:04d}-{part}.png`` の左に
ラベル用の余白を足した新しい画像を ``crops/ai-guides/cell-{idx:04d}-{part}-{clefタグ}.png``
に書く（``cells.json`` は座標にしか使わない——音部記号を `content` フィールドから
読んでいた旧実装は、フェーズ1でベースの音部記号を直しても追従しないバグだった。
2026-09-19 修正。§8 は docs/specs/review-ai.md 参照）。

音名は幹音（自然音）だけ（調号は反映しない。仕様どおり）。線は ``—``、間は ``·`` で表記する。

使い方::

    from review.guides import render_cell_guides, render_run_guides
    from review.score import Score
    score = Score.load('runs/korngold_quartet/p1-4/phase2/base.musicxml')
    render_cell_guides(run_dir, manifest, cells_doc, score, idx=7, part_id='P3')
    render_run_guides(run_dir, idx_list=[5, 7, 8])  # xml_path 省略時は base_path_for(run_dir, 2)
"""

import json
import os
import re
import shutil
import subprocess

from .apply import base_path_for
from .crops import CELL_X_MARGIN_IL, CELL_Y_MARGIN_IL, clip_bbox
from .score import Score

MAGICK_BIN = (os.environ.get("REVIEW_MAGICK_BIN") or shutil.which("magick")
              or "/usr/local/bin/magick")

#: 五線の位置グリッド（line1=0 を基準に半間隔単位）。-6..14 が
#: ちょうど crops.py のセル切り抜きの縦マージン（3 interline = 加線 3 本分）と一致する。
POSITION_MIN = -6
POSITION_MAX = 14

LETTERS = "CDEFGAB"
LETTER_INDEX = dict((c, i) for i, c in enumerate(LETTERS))

#: clef sign -> その clef が指す基準音（sign 自体が意味する音名。line 番号はどの線に
#: 乗るかだけを決める）。percussion 等 pitch を持たない clef は含まない。
SIGN_REF = {"G": ("G", 4), "F": ("F", 3), "C": ("C", 4)}

_CLEF_RE = re.compile(r"^([A-Za-z]+)(\d*)(?:\((-?\d+)\))?$")


class GuideError(Exception):
    pass


def parse_clef(clef_str):
    """``'G2'`` / ``'C3'`` / ``'F4'`` / ``'G2(-1)'`` -> ``(sign, line, octave_change)``。"""
    m = _CLEF_RE.match(str(clef_str).strip())
    if not m:
        raise GuideError("clef の書式が不正: %r" % (clef_str,))
    sign = m.group(1)
    line = int(m.group(2)) if m.group(2) else None
    octave_change = int(m.group(3)) if m.group(3) else 0
    return sign, line, octave_change


def pitch_at_position(clef_str, position):
    """五線位置グリッド ``position``（line1=0, 半間隔単位）の幹音名 ``(step, octave)``。

    pitch を持たない clef（percussion 等）や line が無い clef では None を返す。
    """
    sign, line, octave_change = parse_clef(clef_str)
    ref = SIGN_REF.get(sign)
    if ref is None or line is None:
        return None
    ref_step, ref_octave = ref
    ref_absolute = ref_octave * 7 + LETTER_INDEX[ref_step] + 7 * octave_change
    ref_position = (line - 1) * 2
    absolute_p = ref_absolute + (position - ref_position)
    octave_p = absolute_p // 7
    letter_p = LETTERS[absolute_p % 7]
    return letter_p, octave_p


def label_for_position(clef_str, position):
    """``'F5'`` のような表示用ラベル文字列（不明なら None）。"""
    pitch = pitch_at_position(clef_str, position)
    if pitch is None:
        return None
    return "%s%d" % pitch


def _clef_tag(clef_str):
    """clef 文字列をファイル名に使える形にする（``'G2(-1)'`` -> ``'G2-1'``）。

    出力ファイル名にこのタグを含めることで、同じ (idx, part) でもベース XML の
    音部記号が違えば別ファイルになる——``crops/`` を複数の run 間でシンボリック
    リンク共有していても、古いベースの目盛り画像を取り違えて再利用しない
    （2026-09-19 に見つかったバグの再発防止。docs/specs/review-ai.md §8）。
    """
    return re.sub(r"[^A-Za-z0-9-]+", "", str(clef_str))


# --------------------------------------------------------------------------- 幾何

def _avg(entry):
    return (entry["yLeft"] + entry["yRight"]) / 2.0


def cell_crop_geometry(cell, page_w, page_h):
    """``cells.json`` の 1 セル record から、``crops/ai/cell-*.png`` を生成したときと
    **同じ** bbox（クリップ済み x,y,w,h）と、五線位置グリッドの各位置の
    局所（クロップ内）y 座標を返す。

    ``review/crops.py`` の ``cell_bbox`` と同じ式・同じマージン定数を使うので、
    既存の切り抜き画像とピクセル単位で一致する（``il`` は ``bbox.h / 4.0`` -- これは
    ``omr.PartStaff.interline`` の定義そのもの）。
    """
    bbox = cell["bbox"]
    il = bbox["h"] / 4.0
    x0 = bbox["x"] - CELL_X_MARGIN_IL * il
    x1 = bbox["x"] + bbox["w"] + CELL_X_MARGIN_IL * il
    y0 = bbox["y"] - CELL_Y_MARGIN_IL * il
    y1 = bbox["y"] + bbox["h"] + CELL_Y_MARGIN_IL * il
    cx, cy, cw, ch = clip_bbox(x0, y0, x1, y1, page_w, page_h)

    # line1（五線の一番下）= bbox.y + bbox.h、line5（一番上）= bbox.y。
    line1_y_page = bbox["y"] + bbox["h"]
    positions = []
    for p in range(POSITION_MIN, POSITION_MAX + 1):
        y_page = line1_y_page - p * (il / 2.0)
        positions.append({"position": p, "isLine": p % 2 == 0,
                          "yLocal": y_page - cy})
    note_x0 = bbox["x"] - cx
    note_x1 = note_x0 + bbox["w"]
    return {"crop": (cx, cy, cw, ch), "il": il, "positions": positions,
            "noteX0": note_x0, "noteX1": note_x1}


# --------------------------------------------------------------------------- 画像生成

LABEL_TEXT_COLOR = "#222222"
GUIDE_LINE_COLOR = "rgba(40,110,220,0.32)"
LEDGER_LINE_COLOR = "rgba(180,60,40,0.35)"


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("magick failed: %s\nstdout=%s\nstderr=%s"
                            % (cmd, r.stdout, r.stderr))


def build_guide_commands(src_path, geometry, clef_str, out_path,
                         clef_change_note=None, magick_bin=None):
    """1 セル分の magick コマンド（引数リスト）を組み立てる。"""
    il = geometry["il"]
    pointsize = max(13, int(round(il * 0.30)))
    label_width = max(118, pointsize * 7)
    crop_w, crop_h = geometry["crop"][2], geometry["crop"][3]
    total_w = crop_w + label_width
    total_h = crop_h + (18 if clef_change_note else 0)

    cmd = [magick_bin or MAGICK_BIN, "-size", "%dx%d" % (total_w, total_h), "xc:white",
           "(", src_path, ")", "-geometry", "+%d+0" % label_width, "-composite"]

    # ガイド線（五線・加線の位置だけ。間には線を引かない）
    x0 = label_width + geometry["noteX0"]
    x1 = label_width + geometry["noteX1"]
    for pos in geometry["positions"]:
        if not pos["isLine"]:
            continue
        y = pos["yLocal"]
        is_ledger = pos["position"] < 0 or pos["position"] > 8
        color = LEDGER_LINE_COLOR if is_ledger else GUIDE_LINE_COLOR
        cmd += ["-fill", "none", "-stroke", color, "-strokewidth", "1",
                "-draw", "line %.1f,%.1f %.1f,%.1f" % (x0, y, x1, y)]

    # ラベル文字（線は "—"、間は "・"）
    cmd += ["-stroke", "none", "-fill", LABEL_TEXT_COLOR,
            "-pointsize", str(pointsize), "-font", "Helvetica"]
    for pos in geometry["positions"]:
        label = label_for_position(clef_str, pos["position"])
        if label is None:
            continue
        marker = "—" if pos["isLine"] else "·"
        text = "%s %s" % (label, marker)
        text = text.replace("'", "")
        ty = pos["yLocal"] + pointsize * 0.32
        cmd += ["-draw", "text 6,%.1f '%s'" % (ty, text)]

    if clef_change_note:
        note = clef_change_note.replace("'", "")
        cmd += ["-pointsize", str(max(11, pointsize - 2)),
                "-draw", "text 6,%d '%s'" % (total_h - 5, note)]

    cmd.append(out_path)
    return cmd


def render_cell_guides(run_dir, manifest, cells_doc, score, idx, part_id,
                       out_dir=None, magick_bin=None, force=False):
    """1 セルの目盛り付き画像を生成する。

    音部記号（小節頭の有効 clef と、小節途中の変化 ``midAttributes``）は ``score``
    （呼び出し側が解決したベース XML から読んだ ``review.score.Score``）から都度取る。
    ``cells_doc``（cells.json）は座標（bbox・staffLines・sheet 番号）にしか使わない
    ——cells.json の `content` フィールドは `prepare` 実行時点のベースで固定されて
    おり、フェーズ1で音部記号を直した後のベースに追従しないため（過去のバグ。
    docs/specs/review-ai.md §8）。

    返り値: ``{"path": "crops/ai-guides/cell-0007-P3-C3.png", "clef": "C3",
    "clefChangeNote": str か None, "generated": bool}``。出力ファイル名は
    ``cell-{idx:04d}-{part}-{clefタグ}.png``——同じ (idx, part) でもベースの
    音部記号が違えば別ファイルになる（`crops/` の run 間シンボリックリンク共有下でも
    古い画像を取り違えない）。
    """
    key = "%s:%d" % (part_id, idx)
    cell = (cells_doc.get("cells") or {}).get(key)
    if cell is None:
        raise GuideError("cells.json に %s がありません" % key)
    sheet_no = cell["sheet"]
    sheet_info = None
    for s in manifest.get("sheets") or []:
        if s.get("sheet") == sheet_no:
            sheet_info = s
            break
    if sheet_info is None:
        raise GuideError("manifest に sheet %s がありません" % sheet_no)
    page_w, page_h = sheet_info["width"], sheet_info["height"]

    try:
        content = score.cell_content(part_id, idx)
    except (KeyError, IndexError):
        raise GuideError("ベース XML に %s がありません" % key)
    clef_str = (content.get("attributes") or {}).get("clef")
    clef_change_note = None
    for mid in content.get("midAttributes") or []:
        if mid.get("clef"):
            clef_change_note = ("小節途中 onset=%s で音部記号が %s に変わる（ラベルは"
                                " 小節頭の %s 基準）" % (mid.get("onset"), mid["clef"], clef_str))
            break
    if clef_str is None:
        raise GuideError("%s に有効な clef がありません" % key)

    ai_dir = out_dir or os.path.join(run_dir, "crops", "ai-guides")
    os.makedirs(ai_dir, exist_ok=True)
    out_name = "cell-%04d-%s-%s.png" % (idx, part_id, _clef_tag(clef_str))
    out_path = os.path.join(ai_dir, out_name)

    src_path = os.path.join(run_dir, cell["crops"]["ai"])
    if not os.path.exists(src_path):
        raise GuideError("元画像がありません: %s" % src_path)

    if not force and os.path.exists(out_path) \
            and os.path.getmtime(out_path) >= os.path.getmtime(src_path):
        return {"path": os.path.relpath(out_path, run_dir), "clef": clef_str,
                "clefChangeNote": clef_change_note, "generated": False}

    geometry = cell_crop_geometry(cell, page_w, page_h)
    cmd = build_guide_commands(src_path, geometry, clef_str, out_path,
                               clef_change_note=clef_change_note,
                               magick_bin=magick_bin)
    _run(cmd)
    return {"path": os.path.relpath(out_path, run_dir), "clef": clef_str,
            "clefChangeNote": clef_change_note, "generated": True}


# --------------------------------------------------------------------------- 一括実行

def load_manifest(run_dir):
    with open(os.path.join(run_dir, "manifest.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def load_cells(run_dir):
    with open(os.path.join(run_dir, "cells.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_xml_path(run_dir, xml_path=None):
    """ガイド生成の音部記号を読むベース XML のパスを決める。

    ``xml_path`` を渡せばそのまま使う（他の CLI の ``--xml`` と同じ、cwd 相対の
    ふつうのパス文字列）。省略時は ``review.apply.base_path_for(run_dir, 2)`` と
    同じ規則——``<run>/phase2/base.musicxml`` があればそれ、無ければ
    ``manifest['source']['musicxml']``（`review/ai.py` の ``AiContext._resolve_xml``
    や `bin/review_ai.py run` のベース選択と同じもの）。
    """
    if xml_path:
        return xml_path
    return base_path_for(run_dir, 2)


def render_run_guides(run_dir, idx_list=None, parts=None, force=False, magick_bin=None,
                      xml_path=None):
    """run 全体（または ``idx_list``）の目盛り付き画像をまとめて生成する。

    音部記号は ``xml_path``（省略時は :func:`resolve_xml_path` の規則）から読んだ
    ``Score`` を全セル共通で使う。
    """
    manifest = load_manifest(run_dir)
    cells_doc = load_cells(run_dir)
    resolved_xml = resolve_xml_path(run_dir, xml_path)
    score = Score.load(resolved_xml)
    part_ids = parts or [p["id"] for p in manifest.get("parts") or []]
    if idx_list is None:
        idxs = sorted(set(c["idx"] for c in (cells_doc.get("cells") or {}).values()))
    else:
        idxs = list(idx_list)
    generated, skipped, errors = [], [], []
    for idx in idxs:
        for pid in part_ids:
            key = "%s:%d" % (pid, idx)
            if key not in (cells_doc.get("cells") or {}):
                continue
            try:
                res = render_cell_guides(run_dir, manifest, cells_doc, score, idx, pid,
                                         force=force, magick_bin=magick_bin)
            except GuideError as exc:
                errors.append({"cell": key, "error": str(exc)})
                continue
            (generated if res["generated"] else skipped).append(key)
    return {"generated": generated, "skipped": skipped, "errors": errors, "xml": resolved_xml}
