# reviewer（M2 / M3 レビュー UI）の進捗

対象仕様: `docs/specs/review-tool.md` §7 / `docs/specs/review-data-cells.md` / `docs/specs/review-data-marks.md`
（M3 は `docs/specs/review-ai.md` §10・`docs/specs/review-data-marks.md` §4.1/§11 も）。
OSMD の使い方は `reviewer/docs/mock-template.html`（モックの実装をコピーしたもの）が正。

最終更新: 2026-09-20（検収で見つかった 2 点を修正: イベント列の提案側が読めない不具合 / 再提案の
実行中に承認・拒否が待たされる不具合。詳細は「検収で見つかった 2 点の修正」節）

## できたこと

### 足場
- Vite 6 + React 19 + TypeScript strict + Tailwind 4 + Biome 2.4.16 + OSMD 1.9.9（tonaly と同じ構成・同じ版）。
- `npx biome check .` 無指摘、`tsc`（クライアント / サーバ・テスト）とも通る、`npm run build` 成功。

### サーバ（`server/`、Vite プラグインで dev と preview の両方に `/api` を生やす）
- `GET /api/runs` / `GET /api/state` / `GET /api/system` / `GET /api/preview` / `GET /api/crop`
- `POST /api/decisions`（`ts` つきで追記 → apply → report・件数・**再描画が必要な段**。重なりは記録を取り消して 409）
- `POST /api/freeze`（freeze → `review_check --phase 2`）
- 楽譜ロジックは持たず `bin/review_apply.py` / `bin/review_check.py` を `execFile` で呼ぶだけ。
  実行ディレクトリ単位で直列化（apply と読み出しが競合しない）。
- パス検証: `run` は `<book>/<run>` の形のみ、`..`・絶対パス・review ルート外・manifest.json の無い所は 400。
  切り抜きは `crops/ui/` 配下のみ（`crops` が別ランへのシンボリックリンクでも配信できるよう、実体ではなく相対パスの形で検証）。
- キャッシュ: 段の抜粋 XML・preview・セル内容（いずれもベースの mtime をキーに含める）、apply の report。

### 画面（`src/`、対訳ビュー）
- 段ブロック（PDF 切り抜き + 直下に OSMD 1 行描画）を縦積み、IntersectionObserver で画面に入った段だけ描画。
- OSMD の SVG 内にマーク矩形（状態色・低確信度は斜線ハッチ・選択は青枠）と小節番号。スタックマークは全パートを貫く 1 矩形。
- PDF 側は選択中セル/スタックに % 座標の枠（状態色）。
- 詳細パネル（右 sticky）とフォーカス表示（3 面横並び・現状と提案後は同じ縮尺）で `MarkDetail` を共通化。
  提案なしのマークは「提案後」の代わりに理由を大きく出し、承認ボタンを無効化。
- イベント列の差分（`evtext.py` と同じ表記を TS で再実装。変わった行に色）。
- キー操作 j/k/a/r/m/u/f/Shift+A/Esc（入力欄では無効）、絞り込み（状態・カテゴリ・出所・提案の有無・確信度）、
  並び（楽譜順/確信度順）、進捗カウンタ、apply 警告バッジ（クリックで内訳）、実行ディレクトリ選択、
  フェーズ切替、［構造を確定］（フェーズ 1 に未決があれば確認 → 確定後は CLI の案内をトースト）。
- マークにホバーで提案後の 1 小節の吹き出し。決定 → 段の再描画完了までの実測を右下のバッジに表示。
- URL クエリ `?run=&phase=&sel=&focus=1` で状態を復元・書き戻し。

### テスト・確認
- `npm test`（node:test + 実際の Vite dev サーバ）8 件すべて green。実データを `os.tmpdir()` にコピーして叩くので
  リポジトリのデータは書き換えない。内容: runs / state / 承認 → 段の XML に反映 → reset で元に戻る /
  重なりの 409 と記録の取り消し / 提案なしの承認は 400・メモ付き拒否 / preview / 切り抜きの許可パス / run のパス検証。
- headless Chrome（CDP 経由）で p.1 フェーズ 2・承認後・フォーカス表示・フェーズ 1 を撮影し目視確認（下記）。
- 計測用 `review/korngold_quartet/p1-eval` は触らず、作業コピー `review/korngold_quartet/p1-eval-ui`
  （crops はリンクのまま）に対してのみ書き込み。確認後はすべて未決に戻してある。

### 実測（`p1-eval-ui`、フェーズ 2 = 148 マーク / 260 セル）
| 操作 | 時間 |
|---|---|
| `GET /api/state`（初回・apply 込み） | 約 0.6–0.8 秒 |
| `GET /api/system`（初回 / キャッシュ） | 約 0.3 秒 / 7 ms |
| `GET /api/preview`（初回 / キャッシュ） | 約 0.7 秒 / 数 ms |
| `POST /api/decisions`（追記 + apply + 検証） | 約 0.5–0.6 秒 |
| 承認 → 段の再描画完了（headless Chrome・Rosetta） | 3.8–7.4 秒（うち OSMD の描画 2.8–5.5 秒） |

headless Chrome が x64 版 + Rosetta のため OSMD の描画が極端に遅い（実ブラウザではモックの実測で 1 段あたり
数百 ms）。**サーバ側の往復は約 0.9 秒**で、実ブラウザならここが支配的になるはず。

### 修正した不具合: 再描画後にマーク矩形がずれる（2026-09-20）

`fitSvg` が px/unit を **表示サイズ**から求めていた（`svg.width.baseVal.value / ページ幅(unit)`）。
初回の fit で width/height 属性を外して `width:100%` にするため、2 回目以降の `fitSvg` では
`width.baseVal.value` が CSS の表示幅（例 984px）を返し、倍率が 10 → 6.95（約 0.70 倍）に落ちていた。
`paint()` は選択やマーク状態が変わるたびに走るので、**承認した直後の再描画で必ず再現**していた。

- 倍率は VexFlow の描画単位そのもの（1 unit = 10px × `osmd.zoom`）から求めるようにした。
  ついでに `SVG の幅 ÷ ページ幅(unit)` は SVG が数 px 広く作られるぶん約 1.1% 大きく、段の右端で
  10px 以上ずれていたのも解消（この誤差は下記アサーションが検出した）。
- viewBox は「まだ付いていなければ素の描画サイズから付ける」に整理（OSMD は描画のたびに `<svg>` を
  作り直すので、viewBox の有無が「この描画で fit 済みか」の印になる）。
- **再発防止**: `assertRectsAligned()`（`src/osmd.ts`）を描画のたびに実行（dev のみ）。各小節と各マーク矩形の
  x/幅を OSMD が描いた VexFlow の五線（px）と突き合わせ、3px を超えてずれていたら `console.error`。
  CDP の確認スクリプトで、承認 → 再描画後に `console.error` が 0 件であることを確認している。
- MiniScore / フォーカス表示の同縮尺計算は `viewBox` の幅しか見ておらず、表示サイズには依存していない（問題なし）。

## M3: ヒント付き再提案・書き出し（2026-09-20）

Python 側（`bin/review_ai.py repropose`・`bin/review_export.py`）は実装済みで、今回は UI 側の配線のみ。
**Python のコードは変更していない**（見つけた点は下記「Python 側で見つけたこと」）。

### サーバ（`server/repropose.ts` 新規、`server/api.ts` に追加）
- `POST /api/repropose` `{run, phase, mark, hint}` → `bin/review_ai.py repropose` を
  `child_process.spawn` で起動し `{jobId}` を即返す（HTTP を張りっぱなしにしない）。
  ジョブは実行ディレクトリ単位の直列化（`python.ts` の `serialized`、apply と同じキュー）に
  乗せるので、実行中は同じ run への apply/preview も順番待ちになる（repropose は 1 回 5〜6 分の
  想定なので、その間ほかのマークの決定は少し待たされる。UI 側は非同期でジョブを投げるだけなので
  操作自体はブロックしない）。同じ `(run, mark)` への二重実行は 409。
- `GET /api/repropose/status?run=&job=` → `{state, stage, elapsedMs, result?, error?}`。
  子プロセスの stderr を tail して `[repropose] start/calling/parsed/done` を `stage` に反映
  （`queued` はサーバ独自の追加ステージで、直列化待ちを表す）。終了コード 2（事前検証エラー）は
  `state:"error"` にして `エラー: ` を除いた本文をそのまま `error` に入れる。
- `POST /api/export` `{run}` → `bin/review_export.py --run <dir>` を実行（**実行ディレクトリ直下に
  書く**。`--out-dir` は使っていない）→ `report.json` を読んで内容ごと返す。
- `GET /api/export/file?run=&name=` → `manual-todo.md`/`report.md`/`report.json` の中身を許可リストで検証して返す。
- `server/plugin.ts`: dev/preview サーバの `httpServer` の `close` イベントで実行中の repropose 子
  プロセスを `kill('SIGTERM')`（`process.exit` 向けの保険も追加）。

### 画面
- 詳細パネル / フォーカス表示（`MarkDetail.tsx`）: ヒント欄（`data-hint-input`、キー `h` でフォーカス）
  ＋［再提案］。押すと 1.5 秒おきに `GET /api/repropose/status` をポーリングし、実行中は
  「AI が原本を読み直しています（5〜6 分かかります）… 経過 N 秒 [stage]」を表示。完了すると
  state を取り直し、`result.newMarkId` があればそのマークを選択状態にする（`App.tsx`。選択直後に
  サイドパネルの一覧側 `scrollIntoView` が先に走ってしまうため、`setTimeout(…, 80)` で詳細パネルを
  上に戻す。`requestAnimationFrame` は headless では効かないことがあり、素の `setTimeout` にした
  ——下記「既知の問題」参照）。差分なし・判読不能・検証エラーはそれぞれの文言をそのまま表示。
  再提案できない条件（承認済み／1 パート×1 小節でない）はボタンを無効化しツールチップに理由を出す。
- `supersedes` の見せ方: `App.tsx` で `marks[].supersedes` から「元マーク id → 新マーク id」の
  Map を作り、既定ではその元マークを一覧・`j`/`k` の巡回（`visible`）から外す（絞り込みの
  「置き換え済みも表示」チェックボックスでオンに戻すと一覧にも淡く表示され、行の
  「→ 再提案あり」をクリックで新マークへ飛べる）。楽譜上（`SystemBlock`）は絞り込みの影響を
  受けない設計なので、置き換え済みマークの矩形は常に薄く（`fill-opacity` を大幅に下げ、
  破線を細かく）描く。詳細パネル側は、選択中のマークが置き換えられていれば
  「→ 再提案あり: … へ」のリンク、選択中のマーク自身が `source:"hint"` なら
  「ヒント: …」「元のマーク: …」を出す（`onJumpTo` で `sel` を差し替えるだけ）。
- ヘッダ（`Header.tsx`）に［書き出し］ボタンと、実行中の repropose 件数バッジ。
  ［書き出し］は `POST /api/export` → `GET /api/export/file?name=manual-todo.md` を呼び、
  `ExportModal.tsx`（新規）で承認率の要約（全体・AI 提案付きのみ・フェーズ別・カテゴリ別・
  出所別・確信度帯別の 6 表）と出力ファイルのパス、`manual-todo.md` を等幅の `<pre>` でそのまま表示。

### 確認方法（claude の実呼び出しはしない）
- `reviewer/tests/api.test.ts` に 5 件追加（計 13 件、すべて green）: `REVIEW_CLAUDE_BIN` を
  テスト内で生成する Python スタブ（プロンプトから idx/part/現状のイベント列を読み取り、末尾の
  音の音名を書き換えて返す。`REVIEW_CLAUDE_STUB_MODE`/`_DELAY_MS` で挙動を切り替え）に差し替えて検証。
  running → done の遷移、`source:"hint"`/`supersedes` 付きマークの追記、二重実行の 409、
  承認済みマークへの repropose がエラーになること、export が 3 ファイルを作ること、
  `export/file` の名前検証。実データ（`review/korngold_quartet/p1-eval`）を `os.tmpdir()` に
  コピーしたフィクスチャに対してのみ実行し、リポジトリのデータは書き換えない。
- headless Chrome（CDP、arm64 の Chromium。x64 + Rosetta より大幅に速い）で、
  `REVIEW_ROOT` を一時コピー（`review/korngold_quartet/p1-eval` を複製し `crops` は
  `p1-4/crops` へ絶対パスの symlink）に向け、上と同じスタブで dev サーバを起動して確認:
  「再提案の実行中」「完了して hint マークが選択された状態（ヒント・元マークの表示つき）」
  「書き出しモーダル」「置き換え済みマークの一覧表示・→ 再提案あり リンク」。
  すべて意図どおり。使い終わったら dev サーバと Chrome は停止した。

## 検収で見つかった 2 点の修正（2026-09-20）

### 1. 詳細パネルの「イベント列（現状 / 提案）」の提案側が読めない

M2 では薄い地色に変更行だけ橙の文字だったが、M3 のどこかで提案側の箱が濃い橙のベタ塗りに
なり、文字がほぼ読めなくなっていた（`repropose-2-done.png` で発覚）。

- **原因**: `.ev.prop` の背景・枠線に `color-mix()` を使っていた（`src/index.css`）。
  Tailwind v4 の CSS 変換（Lightning CSS）が、`color-mix()` 未対応ブラウザ向けのフォールバックを
  自動生成する: `.ev.prop{background:var(--newnote)}` を先に書き、`@supports (color:
  color-mix(in lab,red,red))` が真のときだけ本来の `color-mix(...)` で上書きする、という形に
  ビルドされる（`npm run build` の dist を確認して判明）。手動確認の headless Chromium
  （Playwright 版、`Chromium 110.0.5481.38`）は `color-mix()` 未対応のため `@supports` が
  偽になり、フォールバックの**素の `--newnote`（ベタ塗り）**がそのまま出る。そこに
  `.ev .chg`（変更行の文字色）も同じ `--newnote` を使っていたため、背景と文字がほぼ同色になり
  読めなくなっていた。
- **修正**: `--newnote-soft: #e6dee1`（M2 のスクリーンショットからピクセルサンプリングして
  求めた実測値と一致）を `:root` に追加し、`.ev.prop` の背景をこの固定値に、枠線も
  `color-mix()` を使わない `rgba(194, 65, 12, 0.3)` に置き換えた。`color-mix()` を使わないので
  ブラウザの対応状況に関わらず同じ見た目になる。`.ev .chg`（文字色）は変更していない。
  同じ部品（`MarkDetail.tsx` の `EventDiff`）を詳細パネル・フォーカス表示の両方が使うので
  両方直る。
- **確認**: このバグを実際に再現していた headless Chromium 110（Playwright 版、
  `~/Library/Caches/ms-playwright/chromium-1045`）で、CDP 経由でヒント付き再提案
  （claude はスタブ）を実行し、詳細パネル・フォーカス表示の両方を撮影。変更行だけ橙の文字、
  変更のない行は通常の文字色で、どちらもはっきり読めることを目視確認した。

### 2. 再提案の実行中（5〜6 分）に承認・拒否が待たされる

repropose ジョブが apply/preview/export と同じ直列化キュー（`python.ts` の `serialized`、
実行ディレクトリ単位）に乗っていたため、repropose 実行中は同じ実行ディレクトリへの
承認・拒否・プレビュー取得がキューで順番待ちになっていた（既知の問題として記録済みだった）。

- **修正**: `server/repropose.ts` に repropose 専用の直列化キュー（`serializeRepropose`、
  実行ディレクトリ単位）を追加し、apply/preview/export のキュー（`python.ts` の `serialized`）
  とは分離した。同じ実行ディレクトリへの repropose 同士は marks.json への追記が競合するので
  引き続き直列。同じ `(run, mark)` への二重実行 409 は変更なし。
- **state キャッシュの無効化**: 完了時のポーリング（`GET /repropose/status`）任せだった
  `invalidateApplied` を、ジョブが `done`/`error` になった瞬間（`repropose.ts` の `finish()`）
  に直接呼ぶようにし、クライアントがその後ポーリングし続けなくても確実に無効化されるようにした。
- **元マークが実行中に承認された場合**: Python 側の事前検証（承認済みなら拒否）は起動直後の
  1 回だけなので、その後で承認されるケースは検出できない。新しいマークは（重なりだが）
  そのまま追記されるので、完了結果に `originalApproved: true` を付けるようにし
  （`repropose.ts`、完了時に decisions.jsonl を読んで判定）、UI（`MarkDetail.tsx`）で
  「元のマークが承認済みのため、この再提案を採用するには元の承認を取り消してください」と
  表示するようにした。Python 側の事前検証ロジックは変更していない（仕様どおり）。
- **marks.json の書き込みの原子性（確認）**: repropose・apply/preview/export は別キューになった
  ので実時間で並行しうる。apply 側は marks.json を読むだけなので、書き込みが原子的
  （一時ファイル + `os.replace`）なら壊れた内容を読むことはない。確認した結果:
  `bin/review/ai.py` の `_write_json_atomic`（`repropose`・`promote`・`run`/`resynth` が使う）も、
  `bin/review/checks.py` の `write_rule_marks`（`review_check.py`・`review_prepare.py` が使う）も、
  **どちらも既に**一時ファイル（`<path>.tmp`）に書いてから `os.replace` で置き換える形になって
  いた。**Python の書き込みコードは変更していない。** `tests/review/test_repropose.py` に
  `os.replace` を横取りして「置き換え直前まで宛先は前の内容のまま／置き換え元は既に完全な
  JSON」であることを確認するテストを 1 件追加した（`test_marks_json_write_is_atomic`）。
- **確認（`reviewer/tests/api.test.ts` に 2 件追加）**: claude スタブに数秒の sleep を入れ、
  (a) 再提案が running の間に別マークの承認 POST が 3 秒以内に 200 で返ること・その後
  再提案が done になり hint マークが増えること、(b) 再提案の実行中（`calling` ステージ、
  Python 側の事前検証を通過した後）に元マークを承認しても、完了結果に
  `originalApproved: true` が付き、決定ログ・apply の report と矛盾なく新しいマークが
  未決のまま追記されること、をそれぞれ確認した。

## 次にやること

1. 実ブラウザでの体感確認と、1 件あたり 8 秒以内（仕様 §7 の目標）の実測。
2. `POST /api/freeze` の自動テスト（`review_check` が `.omr` を読むので数十秒かかる。現在は手動確認のみ）。
3. ダークモード（トークンは用意済み。いまは明るい面のみ）。
4. 実ブラウザでの repropose の実測（実際の `claude -p` は 1 回 5〜6 分。UI のポーリング間隔・
   ヘッダのバッジ・キューによる他操作の遅延が実運用でどう感じるかは未確認）。

## 既知の問題

- **headless の計測値は当てにならない**（Rosetta 経由の x64 Chrome）。`--screenshot` フラグ単体では Chrome が
  終了せず画像も出ないことがあり、CDP（`Page.captureScreenshot`）に切り替えた。
- **フォーカス表示の暗幕が headless のスクリーンショットでは薄く写る**。要素は viewport 全体を覆っており
  （`getBoundingClientRect` = 0,0,1440,1313、`elementFromPoint` も暗幕）、hit-test は正しい。
  切り抜き画像の `mix-blend-mode: multiply` が独自レイヤになるのが原因らしく、オーバーレイを開いている間は
  合成を切るようにした（`body:not(.focus-open)`）。実ブラウザでの見え方は未確認。
- OSMD が中身を書き換える要素に React の子要素を置くと `removeChild` で落ちる（修正済み。`SystemBlock` の
  `.osmd-host` と `MiniScore` は innerHTML だけで中身を入れる）。React 側の“子要素なし”を崩さないこと。
- 承認の直後はブラウザが OSMD の再描画で詰まるため、カウンタやトーストの反映が遅れて見えることがある
  （headless では顕著。Shift+A の 2 件目が数秒遅れて見えたのもこれで、決定ログ上は正しく 2 件とも記録されている）。
- `excerpt --part-names` は位置対応なので、プレビューにはマークのパートだけを渡す必要がある（対応済み）。
- **`requestAnimationFrame` は headless（今回の arm64 Chromium）で信頼できない**: repropose 完了後、
  新マーク選択 → 一覧側の `scrollIntoView` の後で詳細パネルを上に戻す処理を最初 `requestAnimationFrame`
  で書いたところ、headless では全く発火せず（タブが非表示扱いで rAF が間引かれる既知の挙動）
  一覧側にスクロールされたまま止まって見えた。素の `setTimeout(fn, 80)` に変えたら headless でも
  再現よく直った。実ブラウザ（タブがアクティブ）なら本来 `requestAnimationFrame` でも動くはずだが、
  headless で切り分けられなかったため保険を兼ねて `setTimeout` を採用した。
- ~~repropose と apply/preview が同じ直列化キューに乗るため、repropose 実行中（実運用で 5〜6 分）は
  同じ実行ディレクトリへの承認・拒否・プレビュー取得がキューで待たされる~~ →
  **検収で見つかった修正（2026-09-20）で解消**。repropose は専用キューに分離し、他の操作を
  待たせないようにした（詳細は上記セクション参照）。
- 手動確認で `REVIEW_ROOT` の一時コピーの `crops` を `review/korngold_quartet/p1-4/crops` への
  symlink にしたところ、ヒント切り抜き（`crops/ai-guides/cell-XXXX-*.png`）がまだキャッシュされて
  いなかった idx（14/16/17 の一部）について、ImageMagick が **p1-4 側の実体に**新しい画像を書いた
  （`crops/` は gitignore 済みで、機械的に作り直せる派生データなので実害はない。marks.json・
  decisions.jsonl・corrected.musicxml など人が書いたデータには一切触れていない）。次に同様の確認を
  するときは、`crops` も丸ごと複製する（symlink にしない）か、既にキャッシュ済みの idx だけを
  使うと、p1-4 に副作用が及ばない。

## Python 側で見つけたこと（直していない）

M2 時点の指摘は M3 で解消済み（下記）。今回の M3 UI 実装・確認では Python 側の新規の不具合は
見つからなかった（`repropose`/`review_export.py` とも仕様どおりに動作した。dry-run・スタブでの
正常系・差分なし・判読不能・承認済みエラー・複数パート scope エラーをひととおり CLI 単体でも
実行して確認済み）。

- ~~`review_apply.py preview` は提案の無いマークを渡すと使えない~~ → **M3 で解消**。
  `preview_mark` が提案の無いマークに `{before, after: null, changes: []}` を返すようになったので、
  `server/api.ts` の `getPreview` から「提案なしは `excerpt` で代替」する分岐を削除し、常に
  `pyPreview` を呼ぶだけにした（`PreviewResponse.after`/`changes` の型もそれに合わせて変更）。
- `excerpt --part-names` の**位置対応**の制約自体は残っている（id 対応 `P1=Vn1` が M3 で追加された
  のは `--part-names` オプションの新しい書き方であって、位置対応をやめたわけではない）。
  UI 側（`server/api.ts` の `getSystem`/`getPreview`）は元々パートの並びを自分で組み立てて渡して
  いたので影響なし——引き続き位置対応のまま使っている。
