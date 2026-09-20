# reviewer — AI 校正レビュー UI（M2 / M3）

Audiveris の MusicXML に付いた**マーク**（AI の指摘 + 機械チェック）を、原本 PDF の切り抜きと
見比べながら 1 件ずつ承認・拒否するための画面。M3 でヒント付き再提案（拒否・未決のマークに
人のヒントを添えて AI に再照合させる）と書き出し（`manual-todo.md` / `report.json` / `report.md`）
を追加した。仕様は [`../docs/specs/review-tool.md`](../docs/specs/review-tool.md) §7、
データは [`review-data-cells.md`](../docs/specs/review-data-cells.md) /
[`review-data-marks.md`](../docs/specs/review-data-marks.md)、再提案 CLI は
[`review-ai.md`](../docs/specs/review-ai.md) §10。

- 楽譜のロジックはすべて Python（`bin/review_apply.py`）にあり、このサーバは `child_process.execFile` で
  それを呼ぶだけの薄い層。ブラウザは渡された MusicXML を OSMD で描くだけ。
- 決定は `phase{1,2}/decisions.jsonl` への追記のみ。`corrected.musicxml` は「ベース + 承認済み」の
  純関数として毎回作り直される（元の XML は書き換えない）。
- OSMD の使い方（1 行描画・viewBox 拡縮・SVG 内に矩形・1 小節プレビューの直列キュー）は
  [`docs/mock-template.html`](docs/mock-template.html)（比較モックの実装をそのまま残したもの）が元。

## 起動

```sh
cd reviewer
npm install
npm run dev            # http://127.0.0.1:5180/
```

`npm run build && npm run preview` でも API は生える（プラグインを dev / preview の両方に登録してある）。

### 対象の実行ディレクトリ

- 既定は `<repo>/review` 以下の `<book>/<run>`（`manifest.json` を持つディレクトリ）を全部列挙し、
  ヘッダのセレクタで切り替える。
- 別の場所を見せたいときは環境変数:

  ```sh
  REVIEW_ROOT=/path/to/review npm run dev      # 相対パスはリポジトリルート基準
  ```

- 起動時の画面は URL クエリで指定できる（スクリーンショットや共有用。画面の操作でも書き戻る）:

  ```
  /?run=korngold_quartet/p1-eval&phase=2&sel=p2-0001-P2-a1&focus=1
  ```

- **計測用の `review/korngold_quartet/p1-eval` を直接汚さないこと。** 動作確認は作業コピーで行う:

  ```sh
  cp -R review/korngold_quartet/p1-eval review/korngold_quartet/p1-eval-ui   # crops はリンクのまま
  ```

  `python3` は `REVIEW_PYTHON` で差し替えられる。

## 画面

- **対訳ビュー**（左）: 段ごとに「原本 PDF の切り抜き」→ その直下に「現在の XML」（OSMD 1 行描画）。
  XML 側のセルにマーク矩形（未決 = 琥珀 / 承認 = 緑 / 拒否 = スレート破線 / 要手修正 = マゼンタ /
  確信度 0.5 未満の未決 = 斜線ハッチ / 選択 = 青枠）、PDF 側は選択中セルに枠。
  段は画面に入ったものだけ描画し、承認・取り消しでは**該当の段だけ**取り直す（所要 ms は段の見出しの右端）。
- **詳細パネル**（右・sticky）: 原本のセル拡大・現状・提案後（変更音符は橙）・理由・イベント列の差分・
  決定ボタン・メモ・ヒント入力。提案の無いマークは「提案後」の代わりに理由を大きく出し、
  承認ボタンを無効にする（拒否 = 問題なし、要手修正 は可）。
- **ヒント付き再提案**（M3）: 詳細パネル下部のヒント欄（`h` でフォーカス）＋［再提案］。
  押すと `POST /api/repropose` でジョブを開始し（ポーリング方式、最大 10 分）、進捗
  （経過秒と stage）を出しながら他のマークの操作は続けられる。実行中のマーク数はヘッダのバッジに出る。
  完了すると state を取り直し、差分ありなら新しいマーク（`source:"hint"`）を選択状態にする。
  差分なし（`newMarkId: null`）や判読不能（`ok:false`）、事前検証エラー（承認済みの元マーク・
  複数パート scope など、終了コード 2）は理由をそのまま表示する。再提案できない条件のときは
  ボタンを無効にしてツールチップに理由を出す（対象は 1 パート×1 小節のマークのみ・承認済みは不可）。
  置き換えられた元マークは一覧・楽譜上に淡く表示し「→ 再提案あり」で新マークへ飛べる。
  新マークの詳細には「ヒント: …」「元のマーク: …」を表示。元マークは既定で一覧・`j`/`k` の巡回
  から外れる（絞り込みの「置き換え済みも表示」でオンにできる）。
- **書き出し**（M3）: ヘッダの［書き出し］で `POST /api/export`（`bin/review_export.py` を実行
  ディレクトリ直下に対して実行）→ 承認率の要約（全体・AI 提案付きのみ・フェーズ別・カテゴリ別・
  出所別・確信度帯別の表）と `manual-todo.md` の内容をモーダルで見せる（出力ファイルのパスも表示）。
- **フォーカス表示**: 3 面（原本拡大 / 現状 / 提案後）を横並びにした大きなオーバーレイ。
  現状と提案後は同じ縮尺（五線 = viewBox 上 40 を基準）。ヒント付き再提案・supersede の表示は
  詳細パネルと共通。
- **絞り込み**: 状態 / カテゴリ / 出所（`hint` も出る）/ 提案の有無 / 確信度のしきい値 /
  置き換え済みも表示、並びは楽譜順（既定）と確信度順。

### キー操作

| キー | 動作 |
|---|---|
| `j` / `k` | 次 / 前のマーク（絞り込み後の一覧の順。既定では置き換え済みの元マークを飛ばす） |
| `a` / `r` / `m` / `u` | 承認 / 拒否 / 要手修正 / 未決に戻す |
| `f` | フォーカス表示の開閉（マークのダブルクリックでも開く） |
| `h` | ヒント付き再提案の入力欄にフォーカス |
| `Shift`+`A` | 選択中マークと同じ小節（idx）の**提案付き未決**マークを全部承認 |
| `Esc` | フォーカス表示を閉じる |

入力欄にフォーカスがある間は無効（`Esc` で入力欄から抜ける）。

## API

すべて localhost のみ。`run` は `<book>/<run>` の形だけを受け付け、`..`・絶対パス・review ルート外は 400。

| メソッド | パス | 返すもの |
|---|---|---|
| GET | `/api/runs` | `manifest.json` を持つ実行ディレクトリの一覧 |
| GET | `/api/state?run=&phase=` | パート・段・セル/スタックの % 座標と切り抜き URL、マーク一覧（決定ログを畳んだ現在状態つき）、件数、直近の apply の report |
| GET | `/api/system?run=&phase=&sheet=&system=` | その段の抜粋 XML（`corrected.musicxml` があればそれ、無ければベース。`--clean` と略称パート名） |
| GET | `/api/preview?run=&phase=&mark=` | `before` / `after`（提案なしは `null`）/ `changes`（そのマーク 1 件分の配列）/ 現在のセル内容。サーバ側でキャッシュ |
| GET | `/api/crop?run=&path=crops/ui/...` | 切り抜き画像（`crops/ui/` 配下のみ） |
| POST | `/api/decisions` | `{run, phase, mark, action, note?}` を `decisions.jsonl` に `ts` つきで追記 → apply → report・件数・**再描画が必要な段**。重なりは記録を取り消して 409 |
| POST | `/api/freeze` | `freeze`（`phase2/base.musicxml` を作る）→ `review_check --phase 2` |
| POST | `/api/repropose` | `{run, phase, mark, hint}` → `bin/review_ai.py repropose` をバックグラウンドで起動し `{jobId}` を返す。同じマークへの二重実行は 409 |
| GET | `/api/repropose/status?run=&job=` | `{state: running\|done\|error, stage, elapsedMs, result?, error?}`。`stage` は stderr の `[repropose] start/calling/parsed/done` を反映（`queued` はサーバ側の直列化待ち） |
| POST | `/api/export` | `{run}` → `bin/review_export.py` を実行ディレクトリ直下に対して実行し、`report.json` の内容と 3 ファイルのパスを返す |
| GET | `/api/export/file?run=&name=` | `manual-todo.md` / `report.md` / `report.json` のいずれかの内容（`name` は許可リストで検証） |

apply・preview・export は実行ディレクトリ単位で直列化してあり、同時リクエストでも
`corrected.musicxml` が競合しない。repropose はそれとは**別の**、実行ディレクトリ単位の直列化
キューに乗る（repropose は `marks.json` に追記するだけで `corrected.musicxml` を書かないので
apply/preview/export とは競合しない。repropose 同士は追記が競合するので直列のまま）ので、
1 回 5〜6 分かかる repropose の実行中でも、同じ実行ディレクトリへの承認・拒否・プレビュー取得は
待たされない。`marks.json` への書き込みは常に一時ファイル + `os.replace` の原子的な置き換え
（`bin/review/ai.py` の `_write_json_atomic` / `bin/review/checks.py` の `write_rule_marks`）
なので、apply 側が読んでいる最中に repropose が書き換えても壊れた内容を読むことはない。
サーバ終了時（dev サーバの close）には実行中の repropose の子プロセスを止める。

## 開発コマンド

```sh
npm run typecheck      # tsc（クライアント + サーバ/テスト）
npm run lint           # biome lint
npm run check          # biome check --write（整形 + import 整列）
npm test               # サーバ API の結合テスト（node:test。実データの一時コピーを作って叩く）
```

テストは `review/korngold_quartet/p1-eval` を `os.tmpdir()` にコピーし（`crops` は元の実体への
シンボリックリンクに張り直す）、`REVIEW_ROOT` をそこに向けて実際の Vite dev サーバを立てる。
リポジトリのデータは書き換えない。repropose のテストは `claude` の実行ファイルをスタブ
（プロンプトから idx/part/現状のイベント列を読み取って差分のある提案を組み立てて返す Python
スクリプト）に差し替え、`REVIEW_CLAUDE_BIN` で渡す。実際の `claude -p` は一切呼ばない。

## 手動確認（headless Chrome）

```sh
REVIEW_ROOT=/path/to/isolated/copy \
REVIEW_CLAUDE_BIN=/path/to/claude-stub.py \
REVIEW_CLAUDE_STUB_MODE=wrong \      # wrong(既定・差分あり) | ok(差分なし) | unreadable
REVIEW_CLAUDE_STUB_DELAY_MS=4000 \   # 「実行中」を目視するための遅延（任意）
npm run dev -- --port 5180 --strictPort
```

headless Chrome は CDP（`Page.captureScreenshot`）で操作する（`--screenshot` フラグは終了しない
ことがある）。ヒント欄は React の controlled input なので、値を入れるときは
`Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set` 経由で `value` を
設定してから `input` イベントを発火させる（`el.value = ...` だけでは React の onChange が発火
しない）。**計測用の `review/korngold_quartet/p1-eval`・`p1-4`・`p1-eval-ui` には書き込まないこと**
（`crops` を p1-4 に symlink すると、ヒント切り抜きの生成キャッシュ（gitignore 済み）が
p1-4 側に増えることがある。原本の PDF 由来データではなく機械的に作り直せるので実害はないが、
避けたい場合は `crops` を丸ごと複製するか、対象の run に既にキャッシュ済みの idx だけを使う）。

## ファイル

```
reviewer/
  vite.config.ts            React + Tailwind + API プラグイン
  server/
    plugin.ts               dev / preview の両方に /api を生やす（close 時に repropose の子プロセスを停止）
    api.ts                  ルーティングと各エンドポイント
    state.ts                manifest/cells/marks/decisions の読み込みと apply のキャッシュ
    python.ts               bin/review_apply.py・review_export.py の呼び出しと実行ディレクトリ単位の直列化
    repropose.ts            bin/review_ai.py repropose のジョブ管理（spawn・進捗の tail・二重実行の 409）
    paths.ts                REVIEW_ROOT とパス検証
  src/
    App.tsx                 画面全体の状態・キー操作・決定の流れ・repropose ジョブのポーリング・export
    components/             Header / SystemBlock / MarkDetail / MarkList / FocusOverlay / MiniScore / ExportModal
    osmd.ts                 OSMD の生成・viewBox 拡縮・セル矩形・1 小節プレビューの直列キュー
                            （矩形が小節に乗っているかの自己点検 assertRectsAligned つき。dev のみ）
    events.ts               CellContent → 等幅のイベント列テキスト（evtext.py と同じ表記）
    shared/api.ts           サーバと共有する型
  tests/api.test.ts         結合テスト（claude スタブでの repropose・export を含む）
  docs/mock-template.html   レイアウト比較モック（OSMD の使い方の実証済みコード）
  PROGRESS.md               実装の進捗・既知の問題
```
