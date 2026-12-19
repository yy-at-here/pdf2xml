#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_export.py -- AI 校正レビューツールの書き出し（M3）。

Python 3.8 / stdlib のみ。仕様 docs/specs/review-tool.md §8（M3）、
docs/specs/review-data-marks.md（書き出しファイルの形式）。

実行ディレクトリ（``--run``）の phase1/phase2 の marks.json・decisions.jsonl・
manifest.json を読み、次の 3 ファイルを書く（既定では ``--run`` 直下、
``--out-dir`` を指定すればそちら）:

* ``manual-todo.md`` -- 要手修正のマーク・拒否されたが機械チェックでは依然おかしい
  セル・未決のまま残ったマークを、ページ→段→小節→パートの順に並べたチェックリスト。
* ``report.json`` / ``report.md`` -- フェーズ別・カテゴリ別・出所別・確信度帯別の
  件数と決定の内訳、承認率（承認 ÷ (承認+拒否+要手修正)）。AI 提案付きマークに
  限った承認率は別掲。決定に付いた note の一覧。

Usage::

    python3 bin/review_export.py --run runs/korngold_quartet/p1-4 \\
        [--out-dir some/other/dir]

読むだけ（実行ディレクトリを書き換えない。3 ファイルは ``--out-dir``、省略時は
``--run`` 直下に書く）。終了コード: 0 = 正常、1 = 使い方の誤り。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root -> review/

from review.report import (                                          # noqa: E402
    build_report, compute_manual_todo, render_manual_todo_markdown,
    render_report_markdown,
)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True, help="レビュー実行ディレクトリ")
    ap.add_argument("--out-dir", default=None,
                    help="出力先（省略時は --run 直下）")
    args = ap.parse_args(argv)

    run_dir = args.run
    if not os.path.isdir(run_dir):
        sys.stderr.write("エラー: run ディレクトリがありません: %s\n" % run_dir)
        return 1
    out_dir = args.out_dir or run_dir
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    report = build_report(run_dir)
    todo_items = compute_manual_todo(run_dir)

    report_json_path = os.path.join(out_dir, "report.json")
    report_md_path = os.path.join(out_dir, "report.md")
    todo_path = os.path.join(out_dir, "manual-todo.md")

    with open(report_json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")
    with open(report_md_path, "w", encoding="utf-8") as f:
        f.write(render_report_markdown(report))
    with open(todo_path, "w", encoding="utf-8") as f:
        f.write(render_manual_todo_markdown(todo_items, run_dir))

    sys.stdout.write(json.dumps({
        "reportJson": report_json_path, "reportMd": report_md_path,
        "manualTodoMd": todo_path, "markCount": report["markCount"],
        "approvalRate": report["approvalRate"],
        "aiProposedApprovalRate": report["aiProposedApprovalRate"],
        "manualTodoCount": len(todo_items),
    }, ensure_ascii=False, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
