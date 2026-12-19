#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_ai.py -- AI 校正レビュー（フェーズ 2・音符）の実行ハーネス CLI。

Python 3.8 / stdlib のみ。仕様は docs/specs/review-tool.md §6, docs/specs/review-ai.md。

Usage::

    python3 bin/review_ai.py run --run runs/korngold_quartet/p1-4 --phase 2 \\
        --idx 5,7,8 --mode verify --model sonnet --tag smoke [--guides] \\
        [--jobs 3] [--dry-run] [--limit-calls 6] [--max-thinking-tokens 8000] \\
        [--prompt-version v1|v2] [--no-tie-pairing]

    # 同じ tag を --idx を分けて複数回実行しても marks.json は消えない
    # （tag の raw/ にある全ユニットから毎回作り直す）。小節線をまたぐタイの
    # 自動対応付け（§4.1）はここでも効く。無効化するなら --no-tie-pairing。
    python3 bin/review_ai.py resynth --run runs/korngold_quartet/p1-4 --tag smoke

    python3 bin/review_ai.py promote --run runs/korngold_quartet/p1-4 --tag smoke

    python3 bin/review_ai.py guides --run runs/korngold_quartet/p1-4 --idx 5,7,8 \\
        [--xml runs/korngold_quartet/p1-4/phase2/base.musicxml]

    # ヒント付き再提案（M3）: 1 セル（1 パート×1 小節）に対して、人のヒントを
    # 最優先の情報として claude -p に渡し、新しいマーク（source:"hint"）を
    # phase2/marks.json に追記する。元マークは消さない。
    python3 bin/review_ai.py repropose --run runs/korngold_quartet/p1-4 --phase 2 \\
        --mark p2-0007-P3-a1 --hint "3拍目の最後はEナチュラル" [--model sonnet] \\
        [--timeout 600] [--dry-run]

claude の実行ファイルは環境変数 ``REVIEW_CLAUDE_BIN``（既定 ``claude``）で差し替えられる。
同じ tag に、既に保存されている raw と違う設定（mode/model/guides/思考上限）で
``run`` しようとすると、呼び出しをせずにエラーで止まる（別の tag を使うこと）。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root -> review/

from review import ai as ai_mod                                        # noqa: E402
from review import ai_structure as struct_mod                          # noqa: E402
from review import guides as guides_mod                                # noqa: E402


def _dump(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def _all_idxs(cells_doc):
    return sorted(int(k) for k in (cells_doc.get("stacks") or {}))


def cmd_run(args):
    if args.phase == 1:
        return _cmd_run_phase1(args)
    ctx = ai_mod.AiContext(
        args.run, args.tag, mode=args.mode, model=args.model,
        guides=args.guides, claude_bin=os.environ.get("REVIEW_CLAUDE_BIN"),
        timeout=args.timeout, limit_calls=args.limit_calls, jobs=args.jobs,
        max_thinking_tokens=args.max_thinking_tokens,
        prompt_version=args.prompt_version or ai_mod.DEFAULT_PROMPT_VERSION,
        tie_pairing=not args.no_tie_pairing)
    valid = _all_idxs(ctx.cells_doc)
    if args.idx:
        idx_list = ai_mod.parse_idx_spec(args.idx, valid=valid)
    else:
        idx_list = valid
    if not idx_list:
        sys.stderr.write("対象の idx がありません（--idx の指定か cells.json を確認）\n")
        return 1
    try:
        result = ai_mod.run(ctx, idx_list, dry_run=args.dry_run)
    except ai_mod.CallLimitExceeded as exc:
        sys.stderr.write("中断: %s\n" % exc)
        return 3
    _dump(result if args.dry_run else result["meta"])
    return 0


def _cmd_run_phase1(args):
    prompt_version = args.prompt_version
    if prompt_version not in struct_mod.VALID_PROMPT_VERSIONS:
        prompt_version = struct_mod.DEFAULT_PROMPT_VERSION
    ctx = struct_mod.StructureAiContext(
        args.run, args.tag, model=args.model,
        claude_bin=os.environ.get("REVIEW_CLAUDE_BIN"),
        timeout=args.timeout, limit_calls=args.limit_calls, jobs=args.jobs,
        max_thinking_tokens=args.max_thinking_tokens, prompt_version=prompt_version)
    if args.systems:
        systems_list = struct_mod.parse_systems_spec(args.systems)
    elif args.idx:
        valid = _all_idxs(ctx.cells_doc)
        idx_list = ai_mod.parse_idx_spec(args.idx, valid=valid)
        systems_list = struct_mod.systems_for_idxs(ctx.manifest, idx_list)
    else:
        systems_list = struct_mod.all_systems(ctx.manifest)
    if not systems_list:
        sys.stderr.write("対象の段がありません（--idx/--systems の指定か manifest を確認）\n")
        return 1
    try:
        result = struct_mod.run(ctx, systems_list, dry_run=args.dry_run)
    except struct_mod.CallLimitExceeded as exc:
        sys.stderr.write("中断: %s\n" % exc)
        return 3
    _dump(result if args.dry_run else result["meta"])
    return 0


def cmd_resynth(args):
    if args.phase == 1:
        result = struct_mod.resynth(args.run, args.tag)
    else:
        result = ai_mod.resynth(args.run, args.tag, tie_pairing=not args.no_tie_pairing)
    _dump(result["meta"])
    return 0


def cmd_promote(args):
    if args.phase == 1:
        doc = struct_mod.promote(args.run, args.tag)
        path = os.path.join(args.run, "phase1", "marks.json")
    else:
        doc = ai_mod.promote(args.run, args.tag)
        path = os.path.join(args.run, "phase2", "marks.json")
    _dump({"markCount": len(doc.get("marks") or []), "path": path})
    return 0


def cmd_repropose(args):
    result = ai_mod.repropose(
        args.run, args.mark, args.hint, model=args.model,
        claude_bin=os.environ.get("REVIEW_CLAUDE_BIN"),
        timeout=args.timeout, max_thinking_tokens=args.max_thinking_tokens,
        dry_run=args.dry_run)
    _dump(result)
    return 0


def cmd_guides(args):
    manifest = guides_mod.load_manifest(args.run)
    cells_doc = guides_mod.load_cells(args.run)
    idx_list = None
    if args.idx:
        valid = sorted(int(k) for k in (cells_doc.get("stacks") or {}))
        idx_list = ai_mod.parse_idx_spec(args.idx, valid=valid)
    parts = args.parts.split(",") if args.parts else None
    result = guides_mod.render_run_guides(args.run, idx_list=idx_list, parts=parts,
                                          force=args.force, xml_path=args.xml)
    _dump(result)
    return 1 if result.get("errors") else 0


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("run", help="claude -p でスタック（フェーズ2）/段（フェーズ1）ごとに照合する")
    pr.add_argument("--run", required=True)
    pr.add_argument("--phase", type=int, default=2, choices=[1, 2])
    pr.add_argument("--xml", default=None, help="未対応（phase2/base.musicxml か"
                                                 " manifest の musicxml を自動使用）")
    pr.add_argument("--idx", default=None,
                    help="例: 5-8,12（省略時は全 idx。フェーズ1ではこの idx を含む段を対象にする）")
    pr.add_argument("--systems", default=None,
                    help="フェーズ1専用。例: 1:2,1:3（sheet:system。--idx より優先）")
    pr.add_argument("--mode", default="verify", choices=list(ai_mod.VALID_MODES),
                    help="フェーズ2専用")
    pr.add_argument("--model", default=ai_mod.DEFAULT_MODEL)
    pr.add_argument("--guides", action="store_true", help="フェーズ2専用")
    pr.add_argument("--jobs", type=int, default=1)
    pr.add_argument("--tag", required=True)
    pr.add_argument("--dry-run", action="store_true")
    pr.add_argument("--limit-calls", type=int, default=None)
    pr.add_argument("--timeout", type=float, default=None)
    pr.add_argument("--max-thinking-tokens", type=int, default=None,
                    help="子プロセスの環境変数 MAX_THINKING_TOKENS に渡す"
                         "（0 で思考無効化、正の値でその予算に制限。既定は claude 任せ）")
    pr.add_argument("--prompt-version", default=None,
                    choices=sorted(set(ai_mod.VALID_PROMPT_VERSIONS)
                                  | set(struct_mod.VALID_PROMPT_VERSIONS)),
                    help="プロンプトの版（省略時はフェーズごとの既定: フェーズ2=%s、"
                         "フェーズ1=%s）" % (ai_mod.DEFAULT_PROMPT_VERSION,
                                          struct_mod.DEFAULT_PROMPT_VERSION))
    pr.add_argument("--no-tie-pairing", action="store_true",
                    help="小節線をまたぐタイの自動対応付け（§4.1、フェーズ2専用）を無効化する")
    pr.set_defaults(func=cmd_run)

    prs = sub.add_parser(
        "resynth", help="呼び出しなしで、tag の raw/ 全体から marks.json/meta.json を作り直す")
    prs.add_argument("--run", required=True)
    prs.add_argument("--phase", type=int, default=2, choices=[1, 2])
    prs.add_argument("--tag", required=True)
    prs.add_argument("--no-tie-pairing", action="store_true",
                     help="小節線をまたぐタイの自動対応付け（§4.1、フェーズ2専用）を無効化する")
    prs.set_defaults(func=cmd_resynth)

    pp = sub.add_parser("promote", help="ai-runs/<tag>/marks.json を phase{1,2}/marks.json に反映")
    pp.add_argument("--run", required=True)
    pp.add_argument("--phase", type=int, default=2, choices=[1, 2])
    pp.add_argument("--tag", required=True)
    pp.set_defaults(func=cmd_promote)

    prp = sub.add_parser(
        "repropose", help="ヒント付き再提案（1 セル、M3）。新しいマークを追記する")
    prp.add_argument("--run", required=True)
    prp.add_argument("--phase", type=int, default=2, choices=[2])
    prp.add_argument("--mark", required=True, help="再提案の元になるマーク id")
    prp.add_argument("--hint", required=True,
                     help="人のヒント（原本 PDF を見た人の情報。最優先で扱う）")
    prp.add_argument("--model", default=ai_mod.DEFAULT_MODEL)
    prp.add_argument("--timeout", type=float, default=None)
    prp.add_argument("--max-thinking-tokens", type=int, default=None)
    prp.add_argument("--dry-run", action="store_true")
    prp.set_defaults(func=cmd_repropose)

    pg = sub.add_parser("guides", help="音名目盛り付き切り抜きを生成する")
    pg.add_argument("--run", required=True)
    pg.add_argument("--idx", default=None)
    pg.add_argument("--parts", default=None, help="例: P1,P3（省略時は manifest の全パート）")
    pg.add_argument("--xml", default=None,
                    help="音部記号を読むベース XML（省略時は phase2/base.musicxml、"
                         "無ければ manifest の source.musicxml）")
    pg.add_argument("--force", action="store_true")
    pg.set_defaults(func=cmd_guides)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ai_mod.AiError as exc:
        sys.stderr.write("エラー: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
