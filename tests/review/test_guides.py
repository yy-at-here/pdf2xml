#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/guides.py のテスト（音名の目盛り付き切り抜き）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

画像生成そのもの（magick 呼び出し）は実データ（runs/korngold_quartet/p1-4）がある
ときだけ確認する。音名計算（clef -> 五線位置 -> 音名）は合成データで常に検証する。
"""

import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review import guides                                              # noqa: E402
from review.apply import base_path_for                                 # noqa: E402
from review.score import Score, clef_element, write_tree_atomic        # noqa: E402

RUN_DIR = os.path.join(REPO, "runs", "korngold_quartet", "p1-4")
MXL_PATH = os.path.join(REPO, "output-run3-p1-4", "korngold_quartet.musicxml")
HAS_DATA = os.path.exists(os.path.join(RUN_DIR, "cells.json")) and \
    os.path.exists(os.path.join(RUN_DIR, "crops", "ai"))
HAS_MAGICK = shutil.which(guides.MAGICK_BIN) is not None or os.path.exists(guides.MAGICK_BIN)


class ClefReferenceTest(unittest.TestCase):
    """review-ai.md / review-tool.md §6 の確認事項:
    ト音記号 G2: 第2線=G4, アルト記号 C3: 第3線=C4, ヘ音記号 F4: 第4線=F3。"""

    def test_treble(self):
        self.assertEqual(guides.pitch_at_position("G2", 2), ("G", 4))   # line 2 (=第2線)
        self.assertEqual(guides.pitch_at_position("G2", 0), ("E", 4))   # 第1線(最下)
        self.assertEqual(guides.pitch_at_position("G2", 8), ("F", 5))   # 第5線(最上)

    def test_alto(self):
        self.assertEqual(guides.pitch_at_position("C3", 4), ("C", 4))   # 第3線(中央)
        self.assertEqual(guides.pitch_at_position("C3", 0), ("F", 3))
        self.assertEqual(guides.pitch_at_position("C3", 8), ("G", 4))

    def test_bass(self):
        self.assertEqual(guides.pitch_at_position("F4", 6), ("F", 3))   # 第4線
        self.assertEqual(guides.pitch_at_position("F4", 0), ("G", 2))
        self.assertEqual(guides.pitch_at_position("F4", 8), ("A", 3))

    def test_ledger_lines_three_each_side(self):
        # F4 clef, 3本の加線（下: 位置-6, 上: 位置14）
        self.assertEqual(guides.pitch_at_position("F4", -6), ("A", 1))
        self.assertEqual(guides.pitch_at_position("G2", 14), ("E", 6))

    def test_octave_change_clef(self):
        # テノール記号（ト音記号 8vb）: G2(-1) の第2線 = G3
        self.assertEqual(guides.pitch_at_position("G2(-1)", 2), ("G", 3))

    def test_line_space_parity_independent_of_clef(self):
        for clef in ("G2", "C3", "F4"):
            for p in range(guides.POSITION_MIN, guides.POSITION_MAX + 1):
                is_line = (p % 2 == 0)
                label = guides.label_for_position(clef, p)
                self.assertIsNotNone(label)
                marker_line = "—" if is_line else "·"
                # ラベル自体はマーカーを含まないが、is_line の計算がクラッシュしないことを確認
                self.assertTrue(len(label) >= 2)

    def test_bad_clef(self):
        with self.assertRaises(guides.GuideError):
            guides.parse_clef("???")

    def test_percussion_like_clef_returns_none(self):
        # sign が pitch を持たない（SIGN_REF に無い）場合は None
        self.assertIsNone(guides.pitch_at_position("percussion2", 0))

    def test_clef_tag_for_filenames(self):
        # 出力ファイル名の disambiguator（docs/specs/review-ai.md §8 のバグ修正）。
        self.assertEqual(guides._clef_tag("C3"), "C3")
        self.assertEqual(guides._clef_tag("G2"), "G2")
        self.assertEqual(guides._clef_tag("F4"), "F4")
        self.assertEqual(guides._clef_tag("G2(-1)"), "G2-1")


@unittest.skipUnless(HAS_DATA, "テストデータがありません: %s" % RUN_DIR)
class GeometryTest(unittest.TestCase):

    def setUp(self):
        self.manifest = guides.load_manifest(RUN_DIR)
        self.cells = guides.load_cells(RUN_DIR)

    def test_geometry_matches_actual_crop_size(self):
        cell = self.cells["cells"]["P3:7"]
        sheet_info = next(s for s in self.manifest["sheets"] if s["sheet"] == cell["sheet"])
        geom = guides.cell_crop_geometry(cell, sheet_info["width"], sheet_info["height"])
        cx, cy, cw, ch = geom["crop"]
        self.assertGreater(cw, 0)
        self.assertGreater(ch, 0)
        # line1 (position 0) はセルの下端寄り、line5 (position 8) は上端寄りにあるはず
        pos_by_p = dict((p["position"], p) for p in geom["positions"])
        self.assertLess(pos_by_p[8]["yLocal"], pos_by_p[0]["yLocal"])
        # 3 加線分の余白（±3 interline）がちょうど crops.py のマージンと一致するので、
        # クリップされていないセルなら最外周の加線がクロップの上下端にほぼ収まる。
        il = geom["il"]
        self.assertAlmostEqual(pos_by_p[guides.POSITION_MAX]["yLocal"], 0, delta=il * 0.5)
        self.assertAlmostEqual(pos_by_p[guides.POSITION_MIN]["yLocal"], ch, delta=il * 0.5)

    def test_positions_span_full_margin(self):
        cell = self.cells["cells"]["P1:0"]
        sheet_info = next(s for s in self.manifest["sheets"] if s["sheet"] == cell["sheet"])
        geom = guides.cell_crop_geometry(cell, sheet_info["width"], sheet_info["height"])
        positions = geom["positions"]
        self.assertEqual(positions[0]["position"], guides.POSITION_MIN)
        self.assertEqual(positions[-1]["position"], guides.POSITION_MAX)


@unittest.skipUnless(HAS_DATA and HAS_MAGICK, "テストデータまたは magick がありません")
class RenderTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-guides-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.manifest = guides.load_manifest(RUN_DIR)
        self.cells = guides.load_cells(RUN_DIR)
        self.score = Score.load(base_path_for(RUN_DIR, 2))

    def test_render_cell_guides_creates_file(self):
        out_dir = os.path.join(self.tmp, "ai-guides")
        res = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, self.score,
                                        7, "P3", out_dir=out_dir)
        self.assertTrue(res["generated"])
        # ファイル名に音部記号タグが入る（P3 idx7 は C3）。
        self.assertTrue(res["path"].endswith("cell-0007-P3-C3.png"), res["path"])
        full_path = os.path.join(RUN_DIR, res["path"])
        self.assertTrue(os.path.exists(full_path))
        self.assertGreater(os.path.getsize(full_path), 0)

    def test_render_is_idempotent_cache(self):
        out_dir = os.path.join(self.tmp, "ai-guides2")
        res1 = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, self.score,
                                         0, "P1", out_dir=out_dir)
        self.assertTrue(res1["generated"])
        res2 = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, self.score,
                                         0, "P1", out_dir=out_dir)
        self.assertFalse(res2["generated"])  # 既存かつ新しいのでスキップ


@unittest.skipUnless(HAS_DATA and HAS_MAGICK and os.path.exists(MXL_PATH),
                     "テストデータまたは magick がありません")
class ClefFollowsBaseScoreTest(unittest.TestCase):
    """回帰テスト（docs/specs/review-ai.md §8）: 目盛りの音部記号は cells.json の
    キャッシュ済み内容ではなく、呼び出し側が渡した ``Score``（ベース XML）から取る。
    同じ (idx, part) でもベースの音部記号が違えばファイル名も変わり、
    crops/ の run 間シンボリックリンク共有下でも古い画像を取り違えない。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-guides-clef-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.manifest = guides.load_manifest(RUN_DIR)
        self.cells = guides.load_cells(RUN_DIR)

    def _score_with_clef(self, part_id, idx, new_clef):
        """``MXL_PATH`` を読み、指定セルの先頭で有効な ``<clef>`` を差し替えた Score を
        返す（フェーズ1でその小節の音部記号を直した「別のベース」を模す）。そのセルの
        ``<measure>`` に ``<attributes><clef>`` が無ければ（値が前の小節から引き継がれて
        いるだけの場合）新しく作って明示的な音部記号変更にする——どちらでも
        ``cell_content(part_id, idx)['attributes']['clef']`` が ``new_clef`` になる。"""
        sc = Score.load(MXL_PATH)
        measure = sc.measure(part_id, idx)
        attrs = measure.find("attributes")
        if attrs is None:
            attrs = ET.Element("attributes")
            measure.insert(0, attrs)
        old_clef = attrs.find("clef")
        if old_clef is not None:
            pos = list(attrs).index(old_clef)
            attrs.remove(old_clef)
            attrs.insert(pos, clef_element(new_clef))
        else:
            attrs.append(clef_element(new_clef))
        sc.invalidate()
        tag = new_clef.replace("(", "").replace(")", "").replace("-", "m")
        out_path = os.path.join(self.tmp, "variant-%s-%s-%d.musicxml" % (tag, part_id, idx))
        write_tree_atomic(out_path, sc.tree, header=sc.header, tail=sc.tail)
        return Score.load(out_path)

    def test_label_and_filename_follow_the_passed_score_not_cells_json(self):
        out_dir = os.path.join(self.tmp, "ai-guides")
        score_g2 = self._score_with_clef("P3", 11, "G2")
        res_g2 = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, score_g2,
                                           11, "P3", out_dir=out_dir)
        self.assertEqual(res_g2["clef"], "G2")
        self.assertTrue(res_g2["path"].endswith("cell-0011-P3-G2.png"), res_g2["path"])

        score_c3 = self._score_with_clef("P3", 11, "C3")
        res_c3 = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, score_c3,
                                           11, "P3", out_dir=out_dir)
        self.assertEqual(res_c3["clef"], "C3")
        self.assertTrue(res_c3["path"].endswith("cell-0011-P3-C3.png"), res_c3["path"])

        # 別ファイルとして残るので、片方を生成しても他方が取り違えられない。
        self.assertNotEqual(res_g2["path"], res_c3["path"])
        self.assertTrue(os.path.exists(os.path.join(RUN_DIR, res_g2["path"])))
        self.assertTrue(os.path.exists(os.path.join(RUN_DIR, res_c3["path"])))

    def test_cells_json_stale_clef_is_ignored(self):
        # cells.json 自体の content.attributes.clef（この run では G2）と違う値を
        # score 側だけに与えても、生成されるラベルは score 側に従う。
        cached_clef = self.cells["cells"]["P3:11"]["content"]["attributes"]["clef"]
        score_c3 = self._score_with_clef("P3", 11, "C3")
        self.assertNotEqual(cached_clef, "C3")
        out_dir = os.path.join(self.tmp, "ai-guides3")
        res = guides.render_cell_guides(RUN_DIR, self.manifest, self.cells, score_c3,
                                        11, "P3", out_dir=out_dir)
        self.assertEqual(res["clef"], "C3")


class ResolveXmlPathTest(unittest.TestCase):
    """``bin/review_ai.py guides --xml`` の解決規則（docs/specs/review-ai.md §8）。"""

    def test_explicit_xml_wins(self):
        self.assertEqual(guides.resolve_xml_path(RUN_DIR, "some/explicit.musicxml"),
                         "some/explicit.musicxml")

    @unittest.skipUnless(HAS_DATA, "テストデータがありません: %s" % RUN_DIR)
    def test_defaults_to_base_path_for_phase2(self):
        self.assertEqual(guides.resolve_xml_path(RUN_DIR), base_path_for(RUN_DIR, 2))


if __name__ == "__main__":
    unittest.main()
