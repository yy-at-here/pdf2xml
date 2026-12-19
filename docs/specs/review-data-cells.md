# manifest.json / cells.json — スキーマ (M0 データ基盤)

`docs/specs/review-tool.md` §4.1/§6 の実装。生成元: `bin/review_prepare.py`
（`review/omr.py` + `review/mapping.py` + `review/crops.py` + `review/score.py`）。

対象ファイルは `runs/<book>/<run>/manifest.json` と `runs/<book>/<run>/cells.json`。
両方とも git に入れる想定（`crops/` だけ `.gitignore`）。`bin/review_prepare.py` は既存ファイルが
あれば同じ入力から同じ内容を再生成する（冪等）。

## 用語の対応

- **stack（.omr の用語）= スタック（仕様書の用語）**: Audiveris の `<stack>` は 1 小節分の
  縦の列で、そのシステムの全パートに共通の `left`/`right` を持つ。つまり
  `review-tool.md` §2 の「スタック: ある idx の全パート」と同じもの。CAUTIONARY な
  スタック（段末の予告記号）は小節ではないので `idx` を持たない。
- **idx**: `review/mapping.py` が「シート昇順→システム昇順→スタック左→右」の順に
  実スタックを並べて 0 始まりで振った通し番号。MusicXML 側の `<part>` の文書順
  measure index と 1:1 に対応する（対応付けの検算は後述）。

## manifest.json

```jsonc
{
  "version": 1,
  "generatedAt": "2026-09-19T12:00:00Z",
  "tool": { "name": "review_prepare.py", "version": "0.1" },
  "source": {
    "omr": "../../../output-run3-p1-4/korngold_quartet.omr",        // 実行ディレクトリ基準
    "musicxml": "../../../output-run3-p1-4/korngold_quartet.musicxml",
    "omrSha256": "…",
    "musicxmlSha256": "…"
  },
  "sheets": [
    { "sheet": 1, "width": 5063, "height": 7136, "crops": { "ui": "crops/ui/page-1.webp" } }
  ],
  "parts": [
    { "id": "P1", "name": "Violin 1" },
    { "id": "P2", "name": "Violin 2" },
    { "id": "P3", "name": "Viola" },
    { "id": "P4", "name": "Cello" }
  ],
  "systems": [
    {
      "sheet": 1, "system": 1, "idxFrom": 0, "idxTo": 4,
      "bbox": { "x": 327, "y": 1236, "w": 4488, "h": 1310 },
      "crops": { "ai": "crops/ai/system-1-1.png", "ui": "crops/ui/system-1-1.webp" }
    }
  ],
  "mappingWarnings": [
    { "kind": "count-mismatch", "sheet": 2, "system": 3, "detail": "…" }
  ],
  "measureCounts": { "P1": 65, "P2": 65, "P3": 65, "P4": 65 },
  "cellCount": 260
}
```

- `source.omr` / `source.musicxml` は **パス文字列そのもの**
  （`{path,sha256}` のようなネストしたオブジェクトにはしない）。`source.omrSha256` /
  `source.musicxmlSha256` にファイル全体の sha256（内容が変わったことを検知するためのもの。
  `--sheets` で一部だけ処理していても、ファイル全体のハッシュを書く）。
  **`manifest['source']['musicxml']` / `['omr']` は `review/apply.py` の
  `resolve_manifest_path()`（`resolve_source()` 経由）が直接パスとして読む（文字列であることが前提）。
  `manifest['parts']` も同ファイルが読む。どちらもキー名・型を変更しない。**
- パスの基準（2026-12 から）: `review_prepare.py` は **実行ディレクトリ（`--out`）からの相対パス**を書く
  （例 `runs/korngold_quartet/p1-4/` なら `../../../output-run3-p1-4/korngold_quartet.musicxml`）。
  これでリポジトリの置き場所や実行ディレクトリの置き場所（`REVIEW_ROOT`）に依存しない。
  それ以前の manifest は **リポジトリルート相対**（上の例の `output-run3-p1-4/korngold_quartet.musicxml`）。
  解決側（`resolve_manifest_path()`、`review.ai.AiContext`、`bin/review_check.py`、UI サーバの
  `basePathFor`）は次の順に探すので、どちらの形式もそのまま読める:
  1. 絶対パスならそのまま
  2. 実行ディレクトリ基準
  3. リポジトリルート基準（旧形式）
  4. カレントディレクトリ基準
  5. 実行ディレクトリの祖先ディレクトリ基準（Python のみ）
- `parts[].name` は MusicXML の `<part-name>`（この楽譜は 4 パートとも `"Voice"` — 手掛かりに
  ならない）ではなく、`tools/dump_mxl.py` の `PART_NAMES` と同じ固定表（Violin 1/Violin
  2/Viola/Cello）を使う。
- `systems[].bbox` は **crops/ai/system-*.png と同じ矩形**（マージン込み。§「切り抜きの余白」参照）。
  ページ画像 px。UI がページ画像上にシステムの枠を描くときはこの bbox をそのまま使える。
- `mappingWarnings` は `review/mapping.py` の `MappingResult.warnings` をそのまま
  JSON化したもの。`kind` は `count-mismatch`（あるシステムで実スタック数と XML 側の
  小節数が合わない）/ `width-ratio`（幅比が閾値 6pt 以上ずれる）/
  `part-disagreement`（パート間で `<print>` の区切り位置が食い違う）/
  `measure-count-mismatch`（パート間で総小節数が違う）/
  `sheet-page-count-mismatch`（`--sheets` の枚数と MusicXML 側のページ数が合わない）。
  p1-4 の現行データでは **0 件**（後述）。

## cells.json

```jsonc
{
  "cells": {
    "P3:7": {
      "idx": 7, "part": "P3", "number": "7", "implicit": false,
      "sheet": 1, "system": 2,
      "bbox": { "x": 2531, "y": 3762, "w": 995, "h": 148 },
      "pctOfSystem": { "l": 45.86, "t": 21.97, "w": 22.16, "h": 42.34 },
      "pctOfPage":   { "l": 50.01, "t": 52.72, "w": 19.65, "h": 2.07 },
      "staffLines": [
        { "yLeft": 3765.1, "yRight": 3767.0 },
        { "yLeft": 3801.9, "yRight": 3803.9 },
        { "yLeft": 3838.7, "yRight": 3840.7 },
        { "yLeft": 3875.5, "yRight": 3877.5 },
        { "yLeft": 3907.9, "yRight": 3909.6 }
      ],
      "crops": { "ai": "crops/ai/cell-0007-P3.png", "ui": "crops/ui/cell-0007-P3.webp" },
      "hash": "…sha1…",
      "status": "OK", "expected": "4", "actual": "4",
      "content": { "attributes": { "time": "4/4", "timeSymbol": "common", "key": -3, "clef": "C3" },
                    "midAttributes": [], "voices": { "1": [ /* … */ ] } }
    }
  },
  "stacks": {
    "7": {
      "sheet": 1, "system": 2, "left": 2531, "right": 3526,
      "special": null, "omrExpected": "1", "omrDuration": "1", "omrExcess": null,
      "abnormalParts": [],
      "bbox": { "x": 2531, "y": 2993, "w": 995, "h": 1292 },
      "pctOfSystem": { "l": 45.86, "t": 0.0, "w": 22.16, "h": 100.0 },
      "pctOfPage":   { "l": 50.01, "t": 41.93, "w": 19.65, "h": 18.11 },
      "crops": { "ai": "crops/ai/stack-0007.png", "ui": "crops/ui/stack-0007.webp" }
    }
  }
}
```

- **キー**: `cells` は `"{part}:{idx}"`（例 `"P3:7"`）。`stacks` は `"{idx}"`（文字列）。
- `bbox`（cells/stacks 共通）: **切り抜き前の、そのセル/スタック本体そのもの**
  （マージンなし）。ページ画像 px の `x,y,w,h`。
  - cell: `x=stack.left, y=そのパートの staff.y_top, w=stack.right-stack.left,
    h=staff.y_bottom-staff.y_top`
  - stack: `x=stack.left, y=全パート中最小の y_top, w=stack.right-stack.left,
    h=(全パート中最大の y_bottom) - (全パート中最小の y_top)`
- `pctOfSystem` / `pctOfPage`: `bbox` を、その段の `crops/ai/system-*.png`（= manifest の
  `systems[].bbox`）、およびページ画像全体（`sheets[].width/height`）に対する **%** で
  表したもの（`l,t,w,h`）。UI がページ画像やシステム切り抜き画像の上に矩形を重ねる用。
- `staffLines`: そのセルの x 範囲（`stack.left`/`stack.right`）における 5 本の五線の y を、
  各線の点列から線形補間したもの（`omr.PartStaff.staff_lines_range`）。上から下の順。
  音名の目盛りを描くための材料（review-tool.md §6 の「目盛り付き拡大画像」）。
- `hash` / `status` / `expected` / `actual` / `content`: `review/score.py` の
  `cell_hash` / `fill_status` / `cell_content` をそのまま埋める。**`score.py` が読み込め
  ない環境では cell ごとに `null` を入れ、cells.json の末尾（トップレベル）に
  `"scoreUnavailable": true` を立てる**（M0 の受け入れ条件 4 は score.py が使える場合の話。
  使えない場合でも座標・切り抜きは完成させる）。
- `stacks[idx].abnormalParts`: その idx で Audiveris が `abnormal="true"` を付けた
  パート ID のリスト（`<measure abnormal="true">`）。フェーズ 2 の機械チェック
  （`review/checks.py`）が拾う。

## 切り抜きの余白（interline 単位）

すべて `review/crops.py` の定数。DPI が変わっても同じ見た目になるよう、マージンは
その領域の interline（`il` = 五線間隔 = `(y_bottom-y_top)/4`）の倍数で決める。

| 画像 | x 範囲 | y 範囲 | 備考 |
|---|---|---|---|
| cell (ai/ui) | `stack.left-0.7il` 〜 `stack.right+0.7il` | そのパートの `y_top-3il` 〜 `y_bottom+3il` | `il` = そのパート自身の interline |
| stack (ai/ui) | `stack.left-0.7il` 〜 `stack.right+0.7il` | 最上段パートの `y_top-3il` 〜 最下段パートの `y_bottom+3il` | x の `il` はシステム内 4 パートの平均、y は各端のパート自身の `il` |
| system (ai/ui) | 全パート `left` の最小 `-1.5il` 〜 全パート `right` の最大 `+1.5il` | 最上段パートの `y_top-5il` 〜 最下段パートの `y_bottom+4.5il` | x の `il` はシステム平均、y は各端のパート自身の `il` |
| page (ui のみ) | ページ全体（切り抜きなし） | 同左 | 幅 1100px にリサイズするのみ |

ページ端では `clip_bbox` でクリップする（`0..width` / `0..height`）。

## UI 系統の変換

- グレースケール化（`-colorspace Gray`）→ Lanczos フィルタでリサイズ → WebP `-quality 75`。
- system: 幅 1800px 固定（高さは比率維持）。
- cell / stack: 50% 縮小（原寸切り抜きの半分）。
- page: 幅 1100px 固定。

## 切り抜きの命名

```
crops/ai/cell-{idx:04d}-{part}.png     例: crops/ai/cell-0007-P3.png
crops/ai/stack-{idx:04d}.png           例: crops/ai/stack-0007.png
crops/ai/system-{sheet}-{system}.png   例: crops/ai/system-1-2.png
crops/ui/cell-{idx:04d}-{part}.webp
crops/ui/stack-{idx:04d}.webp
crops/ui/system-{sheet}-{system}.webp
crops/ui/page-{sheet}.webp
```

## p1-4 の対応付け検算結果（2026-09-19、output-run3-p1-4）

`docs/verification-mvt1-p1-4.md` / `README.md` は **66 小節・264 セル**（`output-final/` の
旧ビルド、フォント小節混入バグ修正前）を前提に書かれているが、今回の入力
`output-run3-p1-4/`（パッチ適用ビルドの 3 回目の実行）はそのバグが直っており
**65 小節/パート・260 セル**になる。`.omr` 側のスタック数（シート別に 13+18+17+17=65）と
MusicXML 側の `<print new-system/new-page>` から数えた小節数が完全に一致し、
`review/mapping.py` の `mappingWarnings` は **0 件**。
