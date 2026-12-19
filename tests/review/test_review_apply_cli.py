#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bin/review_apply.py の CLI ヘルパーのテスト（M3: --part-names の id 対応）。

``excerpt``/``preview`` の ``--part-names`` は、位置対応（``Vn1,Vn2``）に加えて
``=`` を含む id 対応（``P1=Vn1,P3=Va``）も受け付ける。位置対応の既存の挙動は
変えない。実行: python3 -m unittest discover -s tests/review -p "test_*.py"
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

import review_apply  # noqa: E402  (bin/review_apply.py をモジュールとして読む)
from review.apply import ApplyError  # noqa: E402


class ParsePartNamesTest(unittest.TestCase):

    def test_none_when_omitted(self):
        self.assertIsNone(review_apply._parse_part_names(None))
        self.assertIsNone(review_apply._parse_part_names(""))

    def test_positional_list_unchanged(self):
        # '=' を含まなければ、これまでどおり位置対応のリストにする。
        self.assertEqual(review_apply._parse_part_names("Vn1,Vn2,Va,Vc"),
                         ["Vn1", "Vn2", "Va", "Vc"])

    def test_id_mapping_as_dict(self):
        out = review_apply._parse_part_names("P1=Vn1,P3=Va")
        self.assertEqual(out, {"P1": "Vn1", "P3": "Va"})

    def test_id_mapping_can_be_partial_and_out_of_order(self):
        # 一部のパートだけ指定してもよく、scope の並びに依存しない。
        out = review_apply._parse_part_names("P4=Cello")
        self.assertEqual(out, {"P4": "Cello"})

    def test_mixed_format_raises(self):
        with self.assertRaises(ApplyError):
            review_apply._parse_part_names("P1=Vn1,BadToken")

    def test_empty_key_or_value_raises(self):
        with self.assertRaises(ApplyError):
            review_apply._parse_part_names("=Vn1")
        with self.assertRaises(ApplyError):
            review_apply._parse_part_names("P1=")


if __name__ == "__main__":
    unittest.main()
