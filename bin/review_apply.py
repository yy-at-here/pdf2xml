#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_apply.py -- AI 校正レビューツールの適用エンジン CLI。

承認済みマークをベース MusicXML に反映する（apply / freeze）ほか、
UI とデバッグのための抜粋・プレビュー・セル情報の出力を持つ。
Python 3.8 / stdlib のみ。仕様は docs/specs/review-tool.md と
docs/specs/review-data-marks.md。

Usage:
    # 承認済みを適用して <run>/corrected.musicxml を上書きし、report を JSON で出す
    python3 bin/review_apply.py apply --run runs/korngold_quartet/p1-4 --phase 2

    # フェーズ 1 を確定して <run>/phase2/base.musicxml を書く（小節番号を振り直す）
    python3 bin/review_apply.py freeze --run runs/korngold_quartet/p1-4

    # 単独で描画できる抜粋 XML を stdout に出す
    python3 bin/review_apply.py excerpt --xml output-run3-p1-4/korngold_quartet.musicxml \\
        --parts P1,P2,P3,P4 --from 5 --to 8 --clean --part-names Vn1,Vn2,Va,Vc

    # 1 マークの「現状 / 提案後」を JSON で出す（提案後は変更音符に色が付く）
    python3 bin/review_apply.py preview --run runs/korngold_quartet/p1-4 \\
        --phase 2 --mark p2-0007-P3-n3

    # 1 セルの CellContent・ハッシュ・拍の過不足を JSON で出す
    python3 bin/review_apply.py cell --xml output-run3-p1-4/korngold_quartet.musicxml \\
        --part P3 --idx 7

終了コード: 0 = 正常、1 = 使い方の誤り、2 = report に errors がある。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root -> review/

from review import convert                                           # noqa: E402
from review.apply import (                                           # noqa: E402
    ApplyError, apply_run, base_path_for, freeze, load_manifest, load_marks,
    manifest_part_names, preview_mark, run_paths,
)
from review.excerpt import excerpt                                   # noqa: E402
from review.score import Score                                       # noqa: E402


def _dump(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def _split(text):
    if not text:
        return None
    return [s.strip() for s in text.split(",") if s.strip()]


def _parse_part_names(text):
    """``--part-names`` の値を解析する。

    ``=`` を含んでいれば id 対応の辞書（``P1=Vn1,P3=Va``。一部のパートだけ
    指定してもよく、順序に依存しない）にする。含まなければ従来どおり位置対応の
    リスト（``parts`` と同じ並びで zip される）にする——挙動は変えない
    （M3 §8.3、CLI 実装者から報告のあった要望）。
    """
    items = _split(text)
    if items is None:
        return None
    if not any("=" in item for item in items):
        return items
    out = {}
    for item in items:
        if "=" not in item:
            raise ApplyError("--part-names の書式が不正です（id=name の形式に"
                             "揃えてください）: %r" % (item,))
        key, _, value = item.partition("=")
        key, value = key.strip(), value.strip()
        if not key or not value:
            raise ApplyError("--part-names の書式が不正です: %r" % (item,))
        out[key] = value
    return out


def cmd_apply(args):
    tree, report = apply_run(args.run, args.phase, write=True)
    del tree
    _dump(report)
    return 2 if report.get("errors") else 0


def cmd_freeze(args):
    tree, report = freeze(args.run)
    del tree
    _dump(report)
    return 2 if report.get("errors") else 0


def cmd_excerpt(args):
    sc = Score.load(args.xml)
    parts = _split(args.parts) or sc.part_ids
    sys.stdout.write(excerpt(sc, parts, args.idx_from, args.idx_to,
                             clean=args.clean,
                             part_names=_parse_part_names(args.part_names)))
    return 0


def cmd_preview(args):
    paths = run_paths(args.run, args.phase)
    marks = load_marks(paths["marks"])
    mark = None
    for m in marks:
        if m.get("id") == args.mark:
            mark = m
            break
    if mark is None:
        sys.stderr.write("マークが見つかりません: %s (%s)\n"
                         % (args.mark, paths["marks"]))
        return 1
    base = base_path_for(args.run, args.phase)
    names = _parse_part_names(args.part_names)
    if names is None:
        # --part-names を省いたら manifest の parts から拾う（id 対応の辞書になる）
        try:
            names = manifest_part_names(load_manifest(args.run)) or None
        except (IOError, OSError, ValueError):
            names = None
    out = preview_mark(base, mark, clean=not args.no_clean,
                       part_names=names, color=args.color)
    report = out.pop("report")
    out["mark"] = mark.get("id")
    out["errors"] = report.get("errors")
    out["stale"] = report.get("stale")
    _dump(out)
    return 2 if report.get("errors") else 0


def cmd_cell(args):
    sc = Score.load(args.xml)
    _dump({
        "part": args.part,
        "partName": sc.part_names.get(args.part),
        "idx": args.idx,
        "number": sc.measure(args.part, args.idx).get("number"),
        "implicit": sc.measure(args.part, args.idx).get("implicit") == "yes",
        "divisions": sc.state_at0(args.part, args.idx)["divisions"],
        "hash": sc.cell_hash(args.part, args.idx),
        "fillStatus": sc.fill_status(args.part, args.idx),
        "stateBefore": sc.state_before(args.part, args.idx),
        "stateAt0": sc.state_at0(args.part, args.idx),
        "stateAfter": sc.state_after(args.part, args.idx),
        "content": sc.cell_content(args.part, args.idx),
    })
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="review_apply.py",
        description="AI 校正レビューツールの適用エンジン CLI")
    sub = p.add_subparsers(dest="command")

    a = sub.add_parser("apply", help="承認済みを適用して corrected.musicxml を書く")
    a.add_argument("--run", required=True, help="レビュー実行ディレクトリ")
    a.add_argument("--phase", type=int, default=1, choices=(1, 2))
    a.set_defaults(func=cmd_apply)

    f = sub.add_parser("freeze", help="フェーズ 1 を確定して phase2/base.musicxml を書く")
    f.add_argument("--run", required=True, help="レビュー実行ディレクトリ")
    f.set_defaults(func=cmd_freeze)

    e = sub.add_parser("excerpt", help="単独で描画できる抜粋 XML")
    e.add_argument("--xml", required=True)
    e.add_argument("--parts", default=None, help="P1,P2,... 既定は全パート")
    e.add_argument("--from", dest="idx_from", type=int, required=True)
    e.add_argument("--to", dest="idx_to", type=int, required=True)
    e.add_argument("--clean", action="store_true",
                   help="default-x/y・<lyric>・<harmony>・<direction> を落とす")
    e.add_argument("--part-names", default=None, help="Vn1,Vn2,Va,Vc")
    e.set_defaults(func=cmd_excerpt)

    v = sub.add_parser("preview", help="1 マークの現状と提案後")
    v.add_argument("--run", required=True)
    v.add_argument("--phase", type=int, default=2, choices=(1, 2))
    v.add_argument("--mark", required=True)
    v.add_argument("--part-names", default=None)
    v.add_argument("--color", default=convert.CHANGE_COLOR)
    v.add_argument("--no-clean", action="store_true")
    v.set_defaults(func=cmd_preview)

    c = sub.add_parser("cell", help="1 セルの CellContent・ハッシュ・拍の過不足")
    c.add_argument("--xml", required=True)
    c.add_argument("--part", required=True)
    c.add_argument("--idx", type=int, required=True)
    c.set_defaults(func=cmd_cell)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except (ApplyError, IOError, OSError) as exc:
        sys.stderr.write("エラー: %s\n" % (exc,))
        return 1
    except (KeyError, IndexError) as exc:
        sys.stderr.write("見つかりません: %r\n" % (exc,))
        return 1


if __name__ == "__main__":
    sys.exit(main())
