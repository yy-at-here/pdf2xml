# AI 校正レビュー — 実行ハーネス（M1-a: フェーズ 2 / 音符）

状態: 実装（2026-09-19）。上位仕様は [`review-tool.md`](review-tool.md) §6・§8（M1）。
CellContent / marks.json / ハッシュの定義は [`review-data-marks.md`](review-data-marks.md)、
cells.json / crops の定義は [`review-data-cells.md`](review-data-cells.md)。

実装: `bin/review/ai.py`（中核）・`bin/review/evtext.py`（イベント列テキスト）・
`bin/review/guides.py`（音名目盛り付き切り抜き）・`bin/review/prompts/*.md`（プロンプト）。
CLI: `bin/review_ai.py`（run / resynth / promote / guides）・`bin/review_ai_eval.py`（採点）。
計測用ベースの準備には `bin/review_truth_marks.py`（正解データからフェーズ1マークを作る。§9）も使う。
テスト: `tests/review/test_{evtext,guides,ai,ai_eval}.py`（`claude` の実呼び出しはしない。
スタブ実行ファイルに差し替える）。Python 3.8・stdlib のみ。画像加工は `/usr/local/bin/magick`。

```
python3 -m unittest discover -s tests/review -p "test_*.py"
```

---

## 1. イベント列テキスト（`bin/review/evtext.py`）

`bin/dump_mxl.py` の `serialize_display_line` と同じ語彙（`v<voice> @<onset> <pitches>
<type>`）に揃えつつ、AI が書きやすいように音価（`dur`）を `type`/`dots`/連符から
**復元可能な限り復元**する（`dump_mxl.py` の生ティック値 `d=...` の代わり）。

```
v<声部> @<オンセット> <音名> <音価>[.<付点>] [actual:normal] [tupnorm=<type>] [grace]
        [tie=start|stop|stop+start | tie(P)=k,tie(Q)=k2,...] [dur=<分数>] [hidden]
```

- `<オンセット>`: 4分音符=1（`"0"` `"1/2"` `"11/4"`）。
- `<音名>`: 休符は `R`。和音は低い方から `+`（例 `Eb3+Bb3`）。
- `<音価>`: `quarter` `eighth` `16th` ... （MusicXML の `<type>` と同じ語彙）。付点は
  末尾に `.` を重ねる。全休符は `measure-rest`（このときだけ `dur=` が必須）。
- `dur=` は **type から音価が一意に決まらないとき（連符の実際の比率が不明、または
  type が判断できない）だけ**明示する。通常は省略でよい（type/dots/連符比から
  自動計算する: `duration_from_type`）。
- 和音内で音符ごとに tie が違うとき（既知の制約: 同名重複はどのみち区別できない）は
  `tie(Eb3)=start,tie(Bb3)=stop` の形。

`parse_events_text(text)` は行ごとに解析し、失敗した行があっても他の行の解析は続ける
（`errors` にまとめて返す。再試行プロンプトに全部載せられるようにするため）。
`validate_voices(voices, time_str)`:

- **hard_errors**（再試行対象）: 声部内で「onset が直前までの累積音価と一致しない」
  （grace を除く）。パース自体の構文エラーも hard error 扱い。
- **warnings**（再試行しない）: 拍子に対する過不足（原本が既にそうなら許容する方針な
  ので、常に warning に留める）、連符の本数が実際の並びと合わない疑い。

### 差分（マーク合成・採点の共通関数）

`diff_cell_content(old, new)` は声部ごとに `align_for_diff`（`review.convert.align_events`
と同じ DP アルゴリズムだが、**比較キーは onset・音価・音高集合・タイ・grace・連符だけ**
——`type` の表記揺れ・`measureRest`/`hidden` フラグなど「鳴る音に関係しない」差は無視する）
で突き合わせ、`classify_change(old_ev, new_ev)` で `category` を推定する:

| 状況 | category |
|---|---|
| 挿入（旧に無い） | `note-missing` |
| 削除（新に無い） | `note-extra` |
| 片方だけ休符 | `rest` |
| 音高集合が違う（step/octave が違う） | `pitch` |
| 音高集合は同じだが臨時記号（alter）が違う | `accidental` |
| tie が違う | `tie` |
| 連符が違う | `tuplet` |
| dots が違う | `dot` |
| 音価（dur）が違う | `duration` |
| それ以外 | `other` |

`review_ai.py`（マーク合成）と `review_ai_eval.py`（採点）は**どちらもこの
`evtext.diff_cell_content`／`cells_equal` を呼ぶ**（同値判定を 1 箇所に集約）。

---

## 2. ユニット（スタック）とプロンプト

**ユニット = スタック**（1 idx の全パート）。`build_stack_unit(ctx, idx)` が集める:

- `stackImage`: `crops/ai/stack-XXXX.png`
- `contextImage`: 段の切り抜き。`crops/ai/system-*.png` が幅 1400px を超えるときは
  `phase2/ai-runs/<tag>/context/system-S-K.png` に Lanczos 縮小コピーを作ってキャッシュする
  （`crops/ui/*.webp` は流用しない — Read ツールの画像対応形式を PNG に統一するため）。
- パートごとの拡大（`--guides` のときは `crops/ai-guides/cell-XXXX-PID-{clefタグ}.png`
  （§7）。無ければ素の `crops/ai/cell-XXXX-PID.png` にフォールバック）
- 各パートの現在の CellContent・ハッシュ（**常に `Score.cell_hash()`/`cell_content()`
  で都度計算する。cells.json の `hash`/`content` フィールドは読まない**——cells.json は
  別作業で再生成されることがあるため、ai.py は manifest.json と base XML だけを
  信頼できる入力とする）
- 前小節から入るタイ（前セルの最後のイベントの `tie` が `start`/`stop+start` の音）
- `boundary`: `{"prevLast": [(voice, event), ...] か None, "nextFirst": 同左}`——
  前小節の最後のイベント・次小節の最初のイベント（どちらも現状 XML、
  `boundary_events_for_part`）。プロンプト v2 の `${boundary_ties_block}`
  （§2.1）と小節線をまたぐタイの自動対応付け（§4.1）が使う。前/次に小節が
  無ければ（run の端）その側は `None`。

CAUTIONARY スタックや、idx が存在しない場合は `build_stack_unit` が `None` を返す。
**`special="PICKUP"`（弱起）は除外しない**——`stack.get("special")` の真偽だけで
判定していたころは `special="CAUTIONARY"` と同じ扱いで skip されており、idx 0 が
弱起のこの譜面では `--idx 0-...` を指定しても idx 0 が一度も AI に渡らないバグ
だった（2026-09-19 発見・修正。§8）。

`render_stack_prompt(unit, mode, part_names, prompt_version=DEFAULT_PROMPT_VERSION)`
が `bin/review/prompts/notes-{verify,transcribe}-{v1,v2}.md` を `string.Template`
（`$name` 置換。プロンプト本文が JSON の `{...}` を含むため `str.format` は使わない）
で埋める。`twopass` は 1 パスめに `transcribe` テンプレートを使い、現状と食い違った
セルだけ `notes-recheck-{v1,v2}.md`（目盛り付き拡大画像 + 両方の読み + 両方の
テキスト）で再判定する。

### 2.1 プロンプトの版（`--prompt-version`、`PROMPT_TEMPLATES`）

`v1`（据え置き）と `v2`（既定、`DEFAULT_PROMPT_VERSION`）があり、CLI の
`--prompt-version {v1,v2}` で選べる。版はそのまま raw の `promptVersion`
フィールド（テンプレート名。例 `"notes-verify-v2"`）になるので、
キャッシュ署名（§5）・`tag_config_of`（meta の `config`）・混在チェック
（`_ensure_tag_config_matches`、§5.1）に自動的に含まれる——v1/v2 でファイル名が
違うだけで、版を識別するための別フィールドは無い。`resynth` は raw の
`promptVersion` から逆引き（`prompt_version_tag_for_template`）して版を復元する。

v2 で追加したのは、**小節線をまたぐタイの判定材料**（`verify`/`transcribe`/`recheck`
の 3 テンプレート共通）。パートごとに、現状 XML の「前小節の最後のイベント」
「次小節の最初のイベント」の音高とタイの有無をテキストで渡し
（`${boundary_ties_block}`、`_boundary_ties_block`）、判定規則を明記する:
小節の最後の音から小節線を越えて出ていく弧があり次小節の最初に同じ音高があれば
`tie=start`、小節の頭に入ってくる弧があり前小節の最後に同じ音高があれば
`tie=stop`、音高が違えばスラーなので `tie` を付けない、和音は音ごとに判断、
段の切れ目では弧が段末と次段の頭に分かれて印刷される——という内容（`transcribe`
版は「現在の XML の音符情報そのものではない、あくまでタイの有無の判定材料」と
明記し、書き起こしの音高・リズムをこの情報に合わせないよう注意書きを添えている）。
AI 自身が「小節末の弧は小節線を越えるが次小節が見えないのでタイは付けていない」
と `reason` に書くケースが計測で見つかった（読めてはいるが情報不足で確定できて
いない）ことへの対応。片側だけでも判定できなかった場合の保険として、ツール側の
後処理（§4.1）でも対にする。

### claude -p の起動

```
claude -p --output-format json --model <sonnet|opus> \
  --tools Read --allowedTools Read \
  --safe-mode --no-session-persistence \
  --append-system-prompt "<短い役割リマインダ>"
```

（`../tonaly/server/providers/claudeCli.ts` を踏襲: プロンプトは argv ではなく stdin、
`--safe-mode` で CLAUDE.md/hooks を切る。tonaly と違うのは `--tools Read` で
**Read 以外のツールを渡さない**こと、`--permission-mode`/`--dangerously-skip-permissions`
は使わず `--allowedTools Read` だけで完結させていること、`--output-format json`
（`stream-json` ではない）で 1 回の応答に `result`/`total_cost_usd`/`usage` を含む
封筒 JSON を得ること）。`cwd=<run>` にして、画像パスは run 相対のまま渡す
（`--add-dir` は使わない。コンテキスト画像のキャッシュも run の下に置くため）。

実行ファイルは環境変数 `REVIEW_CLAUDE_BIN`（既定 `claude`）で差し替え可能。

**タイムアウト**: 既定 600 秒（配線確認の実測で 1 スタック 300〜365 秒かかったため）。
環境変数 `REVIEW_AI_TIMEOUT`（秒）または CLI の `--timeout SEC` で上書きできる
（`--timeout` は `subprocess.run(..., timeout=...)` にそのまま渡る）。

**`--max-thinking-tokens`**: 指定すると、子プロセスの環境変数 `MAX_THINKING_TOKENS`
にその値をセットする（`0` で思考を無効化、正の値でその予算に制限。省略時は環境を
いじらず `claude` の既定に任せる）。この値は次の 3 箇所に記録される:
`ai-runs/<tag>/raw/stack-XXXX.json` の `maxThinkingTokens` フィールド（かつキャッシュの
署名の一部——値を変えて同じ idx を再実行すると再呼び出しになる）、
`ai-runs/<tag>/meta.json` の `config.maxThinkingTokens`、各マークの
`evidence.maxThinkingTokens`。**注意**: `MAX_THINKING_TOKENS` は `claude --help` には
出てこない環境変数で、`bin/review/ai.py` 側のコメントにあるとおり `claude` バイナリの
静的な文字列解析で実在を確認しただけであり、実際に `-p` 実行で効果が出るかは
（2026-09-19 時点では）実呼び出しで確認できていない。

---

## 3. 出力の解析・検証・再試行

AI の応答テキスト（封筒 JSON の `result` フィールド）から `extract_json_object` が
最初にパースできる JSON オブジェクトを取り出す（`{` の出現位置を順に試し
`json.JSONDecoder.raw_decode` でパース——前後に説明文が混じっていても頑健に取れる）。

各パートについて `validate_ai_part` が `events`（省略時は空扱い）を `evtext` でパースし、
`verdict="wrong"` なのに `events` が無ければエラー、パース/onset 整合性エラーがあれば
そのパートは「壊れている」とみなす。**1 個でも壊れているパートがあれば**（またはそもそも
JSON が取り出せなければ）、元のプロンプトに問題点を追記して **1 回だけ**再送する。
再試行後もまだ壊れているパートは `verdict="unreadable"` に落とし、生出力を保存する。

---

## 4. マーク合成（`synthesize_marks`）

パートごとに:

1. `verdict="unreadable"` -> `category="other"`, `proposal=None` のマーク（judge が
   読み取れなかったことを可視化する）。
2. `structureSuspect=true` -> `category="structure-suspect"`, `proposal=None`
   のマークを**追加で**出す（フェーズ 2 は attributes を変えない）。
3. **`verdict="wrong"` かつ `events` がある、または `always_diff_parts` に含まれる
   パートで `events` がある** -> AI の voices を新しい CellContent にし
   （attributes は現状のセルのものをそのまま使う）、現状と `diff_cell_content` で比較。
   差が無ければマークなし（AI が事実上「現状で良い」と言ったのと同じ扱い）。
   差があれば `category` を差分から推定し、`proposal.measures[pid] = [new_content]` の
   マークを作る（`id` は `p2-{idx:04d}-{part}-a{n}`）。
4. **同じセルに既存の `source:"rule"` マークがあれば**、新しいマークの `source` を
   `"ai+rule"` にし、`evidence.absorbedRuleMarks` にその rule マークの id を記録する
   （`promote` 時に、統合された単独の rule マークは消す——「統合」であって「並記」では
   ない）。
5. AI が「差なし（=ok 相当）」と判定したセルに rule マークがあれば、その場ではマークを
   作らず `disagreements`（`{ruleMarkId, part, idx, aiReason}`）に積む。`promote` が
   その rule マークに `aiDisagrees: true` と `aiDisagreements` を付ける（rule マークは
   残す。仕様どおり「ruleマークがあるのにAIがokとしたセルはruleマークを残して
   aiDisagrees: trueを付ける」）。

**`always_diff_parts`（修正済みバグ、2026-09-19 発見・修正）**: `transcribe` は現在の
XML を見せないモードなので、`verdict="ok"` は「（画像が）読み取れた」という意味でしか
なく「現状の XML と一致する」という意味ではない（プロンプトも「`verdict` は基本 `ok`
を使ってください」と指示している）。以前は `synthesize_marks` が `verify` と同じ
「`verdict=="wrong"` のときだけ比較する」ロジックを無条件で使っていたため、
`transcribe` 単独実行は AI が正しく書き起こしていても**常に 0 マーク**になっていた
（計測で発覚: 12 スタック全部が `verdict:"ok"` + `events` 付きなのに marks.json が
0 件）。修正後は、`_resynth_marks` がその raw（`stack-XXXX.json`）の `mode` を見て、
`"transcribe"` なら（recheck で上書きされなかった＝`verify` 流の判定を経ていない）
パートを `always_diff_parts` として `synthesize_marks` に渡し、それらは `verdict` に
関係なく `events` を必ず現状と比較する。`twopass` の 1 パス目（内部的には
`mode="transcribe"`）も同じ理屈で対象になるが、`run_twopass_stack` 自身の
mismatch 判定（recheck に回すかどうか）はもともと verdict を見ずに直接 diff して
いたため、twopass の**最終結果**はこのバグの影響を受けていなかった（recheck 後の
`verify` 流の判定は元々正しい）。

### 4.1 小節線をまたぐタイの自動対応付け（`pair_boundary_ties`）

計測で、AI の提案が正解と食い違う最大の原因がタイだった（1 パス目でも「小節末の弧は
小節線を越えるが、次小節が見えないのでタイは付けていない」と `reason` に書くなど、
情報不足で確定できていないケースがある）。§2.1 のプロンプト改善に加え、
`_resynth_marks` は marks 合成後に後処理として次を行う（`ctx.tie_pairing`。既定
有効、CLI は `--no-tie-pairing` で無効化）:

`unit_by_idx`（この resynth が処理した idx のうち、実際にユニットが組めたものだけ。
CAUTIONARY 等を除く）で **両方の idx が揃っている隣接セル (idx, idx+1)** だけを対象に、
パートごとに「idx の最後のイベント」と「idx+1 の最初のイベント」（どちらも
「今のところの有効内容」——その (part, idx) に単一セルの `ai`/`ai+rule` 提案マークが
既にあればその提案、無ければベースの現状内容）を比べる。同じ音名が両方の端にあり、
片側にしか tie（前セル側は `start`/`stop+start`、次セル側は `stop`/`stop+start`）が
無ければ、無い側にそれを足す（**双方向**: 前セルに `start` があって次セルに `stop` が
無ければ次セル側を補い、逆に次セルに `stop` があって前セルに `start` が無ければ
前セル側を補う）。両側とも tie が無ければ何もしない（同音の打ち直しかもしれない、
判断材料が無いケース）。和音は音名ごとに独立に判断し、1 回の対で複数音がまとめて
パッチされることもある。

パッチ対象のセルに既存の `ai`/`ai+rule` マークがあれば、その `proposal` を書き換え、
`evidence.autoTiePair: true` を付け、`reason` に対応付けの説明を追記する（元の
`reason` は残す）。無ければ `source:"ai"`・`category:"tie"` の新規マークを作る
（`id` は通常のマークと同じ `MarkIdAllocator` から採番。`confidence` は「タイを
発見した側」の既存マークの confidence を借りる。借りられなければ既定
`AUTO_TIE_DEFAULT_CONFIDENCE = 0.9`）。`reason` は方向で言い分けている:
次セル側を補うときは「前小節 (idx N) からのタイを受ける（自動で対にした）」、
前セル側を補うときは「次小節 (idx N) へ続くタイに合わせて開始を補った（自動で
対にした）」。

対象は「同じ resynth が処理した idx の範囲内の隣接セル」だけ（処理範囲の外の
隣接小節までは遡らない簡略化）。`raw` の内容やキャッシュ署名には影響しない
純粋な後処理なので、`tag_config_of`/`_ensure_tag_config_matches`（§5.1）の対象には
**含まれない**——同じ tag を `--no-tie-pairing` の有無で何度でも resynth し直せる
（`resynth(..., tie_pairing=False)` / CLI `resynth --no-tie-pairing`）。
`_resynth_marks` の戻り値の `stats`（ひいては `meta.json` ではなく呼び出し側が
使う統計）に `tiePairing`（有効だったか）・`autoTiePairCount`・
`autoTiePairMarkIds`（新規作成/変更したマーク id）を含む。

計測（p1-eval, idx 0-12, raw は v1 プロンプトのまま——§9・下表）: `verify`（目盛りなし）
では idx 8→9 の境界で 4 パート全部にタイの対応付けが効き（2 件は既存マークへの
統合、2 件は新規マーク）、検出率 91.7%→100%・完全一致率 59.1%→66.7%・タイのみ不一致
5→2 件に改善した。`verify --guides`/`transcribe --guides` では今回の計測範囲に
対応付けが必要なケースが無く、数値は変化しなかった（=タイ以外の読み取りに悪影響が
出ていないことの確認にもなる）。

---

## 5. 保存先とキャッシュ

```
<run>/phase2/ai-runs/<tag>/
  raw/stack-XXXX.json          プロンプト・生出力・解析結果・所要時間・usage/cost・attempts[]
  raw/cell-XXXX-PID-recheck.json   twopass の再確認 1 セル分
  context/system-S-K.png       縮小したコンテキスト画像（キャッシュ）
  marks.json                   {"version":1,"phase":"notes","marks":[...],"disagreements":[...]}
  meta.json                    モデル・モード・目盛り有無・対象 idx・合計時間/コスト/呼び出し回数
```

**この保存先は実験用**（本番の `phase2/marks.json` は変更しない）。`raw/stack-XXXX.json`
には `mode`/`model`/`guides`/`maxThinkingTokens`/`promptVersion`/`cellHashes`（そのスタックの
各セルの `Score.cell_hash()`）を記録し、次回 `run` で **同じ tag・同じキーの raw があれば
再呼び出ししない**（中断再開。`cellHashes` が変わっていれば——phase1 の修正等で
ベースが変わっていれば——キャッシュは無効とみなして再呼び出しする）。

`promote --tag NAME`: `ai-runs/<tag>/marks.json` を読み、現在の `phase2/marks.json` を
読み（毎回フレッシュに——他の作業がそこを再生成していても追従する）、
そのタグがカバーするセルの既存 `ai`/`ai+rule` マークを新しいものに丸ごと入れ替え、
`absorbedRuleMarks` に挙がった rule マークを削除し、disagreements を該当 rule マークに
annotate して書き戻す。

### 5.1 tag の分割実行・`resynth`・設定混在の検出

`run` は、指定した `--idx` を処理し終えると必ず（キャッシュヒットのみで新規呼び出しが
0 件でも）`ai-runs/<tag>/marks.json`/`meta.json` を **その tag の `raw/` にある全ユニット
から作り直す**（`_resynth_marks`）。そのため、同じ `--tag` に `--idx` を分けて複数回
`run` を実行しても（例: 1 回目 `--idx 0-6`、2 回目 `--idx 7-12`）、後の実行で前回分の
マークが消えることはない——`marks.json` は常に「その tag が今までに処理した idx 全部」
を反映する。`meta.json` の `runs` 配列には実行のたびに 1 エントリ（`idxs`/開始・終了時刻/
呼び出し回数/キャッシュ命中数など）が追記され、`totalCalls`/`totalDurationMs`/
`totalCostUsd`/`markCount` はその時点の `raw/` 全体からの集計値になる。

`resynth --run <dir> --tag NAME`: `claude` を一切呼ばず、`raw/` の内容だけから
`marks.json`/`meta.json` を作り直す（`run` が最後にやることと同じ処理を単体で呼べる
もの。設定を直せない——`raw` の中身から `mode`/`model`/`guides`/`maxThinkingTokens`/
`promptVersion` を復元し、`raw` ファイル間で食い違っていれば `AiError` で止まる）。

**同じ tag に違う設定で `run` しようとするとエラーになる**: `run`（`--dry-run` でも）は
呼び出しの前に、その tag の既存 `raw/` から設定を復元し（`derive_tag_config`）、
今回の `--mode`/`--model`/`--guides`/`--max-thinking-tokens` から導かれる設定
（`tag_config_of`）と比較する。1 つでも違えば **`claude` を一切呼ばずに** `AiError` で
中断する（CLI 終了コード 2）。既存の `raw` が無い tag（新規 tag）には制約はない。
別の設定で試したいときは別の `--tag` を使う。

---

## 6. CLI

```
python3 bin/review_ai.py run --run <dir> --phase 2 [--idx 5-8,12] \
    [--mode verify|transcribe|twopass] [--guides] [--model sonnet|opus] \
    [--jobs 3] --tag NAME [--dry-run] [--limit-calls N] [--timeout SEC] \
    [--max-thinking-tokens N] [--prompt-version v1|v2] [--no-tie-pairing]

python3 bin/review_ai.py resynth --run <dir> --tag NAME [--no-tie-pairing]

python3 bin/review_ai.py promote --run <dir> --tag NAME

python3 bin/review_ai.py guides --run <dir> [--idx 5-8,12] [--parts P1,P3] [--force]

python3 bin/review_ai_eval.py --run <dir> --tag NAME --truth truth.json \
    [--idx 0-12] [--out eval.json]
```

`--xml` は現状未対応（`phase2/base.musicxml` があればそれ、無ければ manifest の
`source.musicxml` を自動選択する——`review.apply.base_path_for` と同じ規則）。
`--dry-run` は `claude` を一切呼ばず、対象 idx ごとのプロンプト版・画像一覧・文字数を返す
（tag の設定食い違いチェックは dry-run でも行う。§5.1）。
`--limit-calls` を超えると `CallLimitExceeded` で即座に中断する（CLI 終了コード 3）。
`run`/`resynth`/`promote` は `AiError` で CLI 終了コード 2。
`--prompt-version`（既定 `v2`。§2.1）は `run` にだけある（`resynth` は raw から復元
する）。`--no-tie-pairing`（§4.1）は `run`/`resynth` どちらにもある。

### 採点コマンドの出力（`review_ai_eval.py`）

巨大な詳細 JSON（セルごとの全フィールド、`rows` を含む）は stdout には出さず、
`--out FILE`（既定 `<run>/phase2/ai-runs/<tag>/eval.json`）に書く。stdout には
2 つの Markdown だけを出す: (1) 要約表（`render_summary_markdown`: 検出率・誤マーク率・
完全一致率・部分一致率・提案なしマーク数・タイのみ不一致数・呼び出し回数と時間/コスト・
カテゴリ/パート/certainty 別の表）、(2) セルごとの 1 行一覧
（`render_rows_markdown`: cell / 正誤 / マーク有無（なし・提案なし・提案あり）/
カテゴリ / 完全一致（○/×/-）/ 部分一致（0..1 または -）/ 備考）。詳細 JSON の保存先は
stderr に 1 行出す。

### 採点指標（`review_ai_eval.py`）

正解ファイル `{"cells": {"P3:7": CellContent + {"certainty": "high|medium|low"}}}` に対し:

- **検出**: `detectionRecall` = 正解と現状が違うセル（本当の誤り）のうちマークが付いた
  割合。`falseMarkRate` = 正解と現状が同じセルのうち誤ってマークが付いた割合。
- **提案**: `exactMatchRate` = マークが付いた誤りセルのうち、提案が正解と
  `diff_cell_content` で完全一致する割合。`partialMatchAvg` = イベント単位の一致率
  （`align_for_diff` の `eq` 件数 / 正解のイベント総数）の平均。
- **提案なしマーク** (`noProposalMarkCount`): マークは付いたが提案が無い件数
  （`structure-suspect`/`unreadable` など）。検出率にはカウントされるが、
  `exactMatchRate`/`partialMatchAvg` の分母には入らない（別掲）。
- **タイのみ不一致** (`tieOnlyMismatchCount`): 誤りセルのうち、「今のままだと何が
  残るか」（提案があればその提案、無ければベースのまま）と正解の差が
  `diff_cell_content` でタイの変化だけになる件数（別掲。誤りセルの母数の内数）。
- カテゴリ別・パート別・certainty 別の内訳（`byCategory`/`byPart`/`byCertainty`。
  それぞれ上記指標一式を再計算したもの）。
- 呼び出しあたりの時間・コスト（`ai-runs/<tag>/meta.json` から）。

正解ファイルが無くても、合成フィクスチャで（`tests/review/test_ai_eval.py`）動作を
検証できる。

---

## 7. 目盛り付き切り抜き（`bin/review/guides.py`）

`cells.json` の `bbox`（マージン無しの元セル矩形）と `staffLines` から、
`bin/review/crops.py` の `cell_bbox` と**まったく同じ計算**（`il = bbox.h / 4.0`、
マージン `CELL_X_MARGIN_IL`/`CELL_Y_MARGIN_IL`、`clip_bbox`）でクロップ枠を再現し、
その枠内でのライン/スペースの局所 y 座標を出す。位置グリッドは line1（最下線）を 0、
半間隔ごとに 1 ずつ増える整数（`POSITION_MIN=-6` 〜 `POSITION_MAX=14`）—— **crops.py の
縦マージン（3 interline）がちょうど加線 3 本分に一致する**ように選んである。

音名は `sign` が意味する音（G→G4, F→F3, C→C4。`<clef-octave-change>` があればその分
オクターブをずらす）と `line`（何線目に乗るか）から一般化した式で計算する
（`review-tool.md` §6 の確認事項 G2=第2線=G4 / C3=第3線=C4 / F4=第4線=F3 を含め、
`tests/review/test_guides.py::ClefReferenceTest` で検証済み）。**調号は反映しない**
（幹音名だけ）。線は `—`、間は `·`。出力は `crops/ai-guides/cell-XXXX-PID-{clefタグ}.png`
（左に余白を足し、ラベルと薄い色のガイド線を重ねる。五線そのものより濃くしない。
`{clefタグ}` は `_clef_tag()` が音部記号文字列から作るファイル名安全な短縮形——同じ
`(idx, part)` でもベースの音部記号が違えば別ファイルになる。§8）。

小節途中で音部記号が変わるセルは、画像下部に注記を1行足すだけ（ラベル自体は
小節頭の音部記号基準のまま）。

---

## 8. 既知の制約

- twopass の recheck は 1 セル（1 パート×1 idx）単位。スタック文脈（他パートとの縦の
  並び）は `stackImage` を添えて補うが、他パートの拡大画像までは見せない。
- 提案のカテゴリは「複数の差分があるときの多数決」（`_category_from_diff`）で 1 つに
  決め打つ。1 マークに複数カテゴリが混在するケースは `reason` の自然文で補う設計で、
  構造化はしていない。
- `context_image_path` は `magick identify` で毎回幅を確認してからキャッシュ判定する
  （安価だが、対象 idx が多いと呼び出し回数がやや増える）。
- 並列実行（`--jobs`）はスタック単位。`twopass` は現状シーケンシャル実行のみ
  （recheck の呼び出し数がスタックごとに可変なため、単純化のため直列にしてある）。
- **修正済みバグ（2026-09-19 発見、同日修正）**: `render_cell_guides`/`render_run_guides`
  （`bin/review/guides.py`）が音部記号ラベルの計算に使う音部記号を、渡された
  `cells_doc`（`cells.json`）の `cells[key].content.attributes.clef` から取っていた。
  `cells.json` はその run の `prepare` 実行時点の（通常はフェーズ1確定前・
  `manifest['source']['musicxml']` の）内容で固定されており、`--xml`/`phase2/base.musicxml`
  を渡す経路が無かった（`bin/review_ai.py guides` にも `--xml` オプションが無かった）ため、
  フェーズ1でその小節の音部記号を修正した後に `guides` を（再）実行しても、目盛り画像の
  ラベルは修正前の音部記号のまま生成されていた（`bin/review/ai.py` の
  `build_stack_unit` は常に `Score.cell_hash()`/`cell_content()`（＝base XML）から
  現状を取っていたので、プロンプト本文の attributes 表記自体は正しく、ズレていたのは
  目盛り画像のラベルだけだった）。検証: mvt1 p.1 の `P3:11` はフェーズ1確定後
  `clef=C3`（アルト記号）になるが、修正前は `crops/ai-guides/cell-0011-P3.png` が
  `cells.json` の pre-freeze な `clef=G2`（ト音記号）のラベルのまま生成されていた。

  **修正内容**: `render_cell_guides` は音部記号（小節頭の有効 clef と
  `midAttributes`）を `cells_doc` からではなく、呼び出し側が渡す
  `review.score.Score`（ハーネスや CLI が解決したベース XML）から都度取るようにした
  （`cells_doc`/`cells.json` は bbox・staffLines・sheet 番号など座標情報にのみ使う）。
  `render_run_guides` は `xml_path` 引数（省略時は
  `review.apply.base_path_for(run_dir, 2)` と同じ規則: `phase2/base.musicxml` が
  あればそれ、無ければ manifest の `source.musicxml`）で `Score` を読んで全セル共通で
  使う。`bin/review_ai.py guides` に `--xml` を追加してこれを指定できるようにした。
  `bin/review/ai.py` 側の呼び出し（`build_stack_unit`／twopass の recheck 用の
  その場生成）は、いずれも既に読み込み済みのハーネス自身の `ctx.sc`
  （同じベース XML から作った `Score`）を渡すよう更新した。
  さらに出力ファイル名を `cell-{idx:04d}-{part}-{clefタグ}.png`
  （例 `cell-0011-P3-C3.png`。タグは `_clef_tag()` が clef 文字列から作る
  ファイル名安全な短縮形、`"G2(-1)"` は `"G2-1"`）に変更し、
  同じ (idx, part) でもベースの音部記号が違えば別ファイルになるようにした
  ——`crops/` を複数の run 間でシンボリックリンク共有していても、ファイル名だけで
  古いベースの目盛り画像との取り違えを構造的に防げる（mtime によるキャッシュ判定に
  頼らない）。旧命名（clef タグ無し）の画像ファイルは既存 run に残るが、どこからも
  参照されない。回帰テストは `tests/review/test_guides.py` の
  `ClefFollowsBaseScoreTest`（フェーズ1相当で clef を書き換えた別ベースを渡すと
  ラベル・ファイル名がそのベースに追従し、cells.json 側のキャッシュされた古い clef は
  無視されることを確認）と `ResolveXmlPathTest`（`--xml` 解決規則）。

- **修正済みバグ（2026-09-19 発見・修正）**: `--idx 0-...` を指定しても **idx 0 が
  一度も AI に渡らない**。`build_stack_unit`（`bin/review/ai.py`）が
  `stack.get("special")` の**真偽だけ**で「CAUTIONARY（段末の予告記号。小節では
  ない）だから飛ばす」判定をしていたため、`special="PICKUP"`（弱起）の idx も
  同じ扱いで skip されていた。この譜面は idx 0 が弱起（`.omr` の
  `<stack special="PICKUP">`）なので、常に idx 0 抜きで実行されていた
  （p1-eval の 3 本の計測 `s1-verify`/`s1-verify-g`/`s1-transcribe-g` の raw が
  いずれも idx 1〜12 の 12 個だけだったことで発覚。idx 0 は弱起で計測対象の
  範囲に含まれてはいたが呼ばれていなかった）。**修正内容**: 判定を
  `stack.get("special") == "CAUTIONARY"` に変更（PICKUP は本物の小節として扱う）。
  CAUTIONARY 自体は `review.mapping` の段階で idx を持たないよう除外される
  契約（`docs/specs/review-data-cells.md`）なので、実質的にはこのチェックは
  「他所で漏れた場合の保険」。回帰テスト:
  `tests/review/test_ai.py::RunStackTest::test_idx0_pickup_stack_is_not_skipped`
  （実データで `special == "PICKUP"` であることと、`build_stack_unit`/`run` が
  idx 0 を処理することを確認）。
- **修正済みバグ（2026-09-19 発見・修正）**: `--mode transcribe` が**常に 0 マーク**
  になる（12/12 スタックとも AI は `verdict:"ok"` + `events` を返しているのに
  marks.json が 0 件——計測で発覚）。原因と修正は §4「`always_diff_parts`」参照。

---

## 9. 精度計測の手順（M1）

本番のレビュー状態（`review/<book>/p1-4/` の `phase1`/`phase2/marks.json` や
`ai-runs/`）を汚さずに M1 の計測を行うため、**計測専用の run ディレクトリ**を別に作る
（例: `review/korngold_quartet/p1-eval/`）。正解データ（`truth/page-N.json`）がある
ページに絞り、AI を全く使わずに「正解どおりに構造（フェーズ1）を確定したベース」を
用意してからフェーズ2の計測に入る。

1. **計測用の run ディレクトリを作る**（`manifest.json`/`cells.json` は既存の run から
   コピー、`crops/` はその run の `crops/` へのシンボリックリンクにする——切り抜きは
   決定的に作れる生成物で大きいため、複製せず使い回す）。
   ```
   mkdir -p review/<book>/<eval-run>/phase1
   cp review/<book>/<base-run>/manifest.json review/<book>/<eval-run>/manifest.json
   cp review/<book>/<base-run>/cells.json    review/<book>/<eval-run>/cells.json
   ln -s ../<base-run>/crops review/<book>/<eval-run>/crops
   ```
   `.gitignore` の `review/**/crops/`（末尾スラッシュ）はシンボリックリンクには効かない
   （ディレクトリそのものにしかマッチしない）ので、リンクを使う場合は
   `review/**/crops`（スラッシュ無し）も併記しておくこと。
2. **正解データから、フェーズ1のマークを機械的に作る**（`bin/review_truth_marks.py`）。
   正解の `attributes`/`midAttributes` が現状と違うセルだけ、提案 = 現状の
   CellContent の attributes/midAttributes を正解の値に差し替えたもの（voices は
   現状のまま）でマークにする。同じ idx で全パートが同じ拍子変更なら 1 件の
   スタックマークにまとめる。
   ```
   python3 bin/review_truth_marks.py \
       --xml <base-run のベース XML> \
       --truth review/<book>/<base-run>/truth/page-N.json \
       --out review/<book>/<eval-run>/phase1/marks.json --idx <対象 idx>
   ```
3. **全マークを approve した decisions.jsonl を作り、freeze する**（フェーズ1確定 =
   `phase2/base.musicxml` を書く。全部 truth 由来のマークなので、機械的に全承認して
   構わない）。
   ```
   python3 bin/review_apply.py freeze --run review/<book>/<eval-run>
   ```
   検証: report の `errors`/`stale`/`conflicts` が空であること、
   `bin/review_truth_check.py --xml review/<book>/<eval-run>/phase2/base.musicxml
   --truth <truth>` の (v) の差分一覧から `attr:`/`midAttributes` 系の不一致が消えて
   いること（残るのは音符（フェーズ2）の差だけ）。
4. **フェーズ2の rule マークを作る**（拍の過不足・`.omr` の abnormal など、
   AI なしで拾えるもの）。
   ```
   python3 bin/review_check.py --run review/<book>/<eval-run> --phase 2 \
       --xml review/<book>/<eval-run>/phase2/base.musicxml
   ```
5. **目盛り付き画像を作る**（音部記号はベース XML から取る。既定で
   `phase2/base.musicxml` があればそれを使う——フェーズ1で音部記号を修正したセルの
   ラベルも正しく追従する。§8 参照）。
   ```
   python3 bin/review_ai.py guides --run review/<book>/<eval-run> --idx <対象 idx>
   ```
   出力ファイル名には音部記号タグが入る（例 `crops/ai-guides/cell-0011-P3-C3.png`）。
   フェーズ1確定前のベースで作った旧い run と `crops/` を共有していても、
   ファイル名が違うので取り違えない。疑わしいセルは画像を直接開いて確認する。
6. **本番呼び出しの前にドライランで入力を確認する**（`claude` は呼ばない。
   プロンプトに出る attributes・画像パスが正しいことを、
   `review.ai.build_stack_unit`/`render_stack_prompt` を直接呼ぶか、
   `--dry-run` の出力（画像一覧・文字数）で確認する）。
   ```
   python3 bin/review_ai.py run --run review/<book>/<eval-run> --phase 2 \
       --idx <確認したい idx> --mode verify --model sonnet --tag <tag> --dry-run
   ```
7. 実測は §6 の `run`（`--tag` を変えて方式ごとに）→ `bin/review_ai_eval.py` で採点する。

---

## 10. ヒント付き再提案（M3、`repropose`）

状態: 実装（2026-09-20）。上位仕様は
[review-tool.md](review-tool.md) §4.4（決定の状態遷移）・§8（M3）。
marks.json 側の形式（`source:"hint"`・`supersedes`）は
[review-data-marks.md](review-data-marks.md) §4.1。

拒否されたマーク（や、提案の無い `rule` マーク）に対して、人が原本 PDF を見て
書いたヒントを添えて **1 セルだけ**再照合させ、新しいマークを追記する機能。
UI の「ヒント入力 + ［再提案］」ボタン（review-tool.md §7）から呼ばれる想定。

### 10.1 対象と入力

対象は `--mark` で指定するマークの `scope` が **1 パート × 1 小節**（`parts` が
1 個、`from == to`）に決まるセル。スタックスコープ（複数パート）は
`AiError`（CLI 終了コード 2）。元マークが `proposal: null` の `rule` マークでも
よい（パートと idx さえ決まればよい）。元マークが既に `approved`
（decisions.jsonl の畳み込みが `approved`）なら、重なりになるので再提案は
`AiError` で拒否される。

実装 `review.ai.repropose(run_dir, mark_id, hint, model=..., claude_bin=...,
timeout=..., max_thinking_tokens=..., dry_run=False)`。内部で
`build_stack_unit(ctx, idx)`（§2）を呼んでそのスタック全体を組み立て、対象
パートだけを残した「ミニ unit」にする（`run_twopass_stack` の recheck と同じ
パターン。`stackImage`/`contextImage` はスタック全体のものを流用する）。
AiContext の tag は固定で `"_repropose"`（`phase2/ai-runs/_repropose/` に
raw を保存する。§10.3）。

プロンプトは新規 `bin/review/prompts/notes-repropose-v1.md`
（`render_repropose_prompt`）。渡す情報:

- このセルの拡大切り抜き（目盛り付き。`cropGuides` があればそれ、無ければ
  `cropAi`）・スタックの切り抜き・段の文脈画像
- 小節頭で有効な attributes（`attrs_line`）
- 前後の小節の端の音とタイの判定規則（v2 の `boundary_ties_block`。§2.1 と同じ）
- **現状のイベント列**（現在の XML。`current_text`）
- **拒否された（または現在の）提案のイベント列**（`proposal_text`。元マークに
  提案があればそれ、無ければ現状と同じ）
- **人のヒント**（`hint_text`。プロンプト冒頭近くに置き「最優先の情報として
  扱ってください」と明記。ただしヒントが画像と明らかに矛盾するときは、
  無理に従わず `reason` にその旨を書くよう指示する）

出力スキーマは verify 系と同じ（1 パート分だけ）: `{"idx", "parts": {"<part>":
{"verdict","confidence","reason","events","structureSuspect"}}}`。検証
（`validate_ai_result`）と 1 回の再試行（`_run_prompt_with_retry`）は既存の
仕組みをそのまま使う。

### 10.2 マーク合成

- `verdict="unreadable"` → 呼び出しは完了しているが判読不能。マークは作らず
  `{"ok": false, "newMarkId": null, "reason": …}` を返す。
- `events` があれば AI の voices を新しい CellContent にし、現状と
  `evtext.diff_cell_content` で比較する（`verdict="ok"` で `events` が無い、
  または diff が空なら「現状のままで良い」の意味）。
- **差が無ければマークを作らない** → `{"ok": true, "newMarkId": null, "reason":
  "ヒントを踏まえた再提案は現状と同じでした（差分なし）"}`。
- 差があれば新しいマークを作り、`phase2/marks.json` に**追記**する（既存の
  マークは一切変更しない。`promote` のような「入れ替え」はしない）:
  - `id`: `p2-{idx:04d}-{part}-h{n}`（`n` はその `(idx, part)` に既にある
    hint マークの最大 `n` + 1。supersede を繰り返しても id が衝突しない）
  - `source: "hint"`、`supersedes: <元マークの id>`
  - `baseHash`: 現在のベース（`ctx.sc`）から計算し直す（元マークの `baseHash`
    は使わない）
  - `evidence`: `{"hint", "model", "promptVersion", "originalMark", "crop"}`
    （`max_thinking_tokens` を指定していれば `"maxThinkingTokens"` も入る）
  - `category`: `_category_from_diff`（既存のマーク合成と同じ関数）
  - `confidence`/`reason`: AI の応答をそのまま使う
- **小節線をまたぐタイの自動対応付け**（§4.1 の `pair_boundary_ties`）は、この
  1 マークの追加に対しても効かせる。隣のセル（`idx-1`/`idx+1`、同じパート）に
  既存の `ai`/`ai+rule` マークがあれば整合を取り、その `proposal` を書き換える
  （逆に、新しく作った hint マーク自身も「そのセルの今の提案」として扱われる
  ——`pair_boundary_ties(..., sources=("ai", "ai+rule", "hint"))` で
  `_mark_index_by_single_cell` の対象出所を広げている。通常の `_resynth_marks`
  からの呼び出しは従来どおり `sources` 省略＝`ai`/`ai+rule` のみ）。新しく
  自動タイマークを作る場合の id 採番（`MarkIdAllocator`）は、既存 marks.json
  の `...-a{n}` id から最大値を読み込んでから使う（`_seed_allocator_from_marks`。
  `_resynth_marks` は毎回 marks.json を丸ごと作り直すのでこの心配が無いが、
  `repropose` は既存ファイルに追記するため、素の allocator だと id が
  衝突しうる）。
- 決定ログには何も書かない（マークを足すだけ）。元マークが `rejected`/`manual`
  のままでも構わない（UI 側が新しい hint マークを見せて再判断させる）。

### 10.3 保存先とキャッシュ

生出力は `phase2/ai-runs/_repropose/raw/{mark_id}-{n}.json`
（`{mark_id}` は `--mark` に渡した**元マークの id**。`{n}` はその元マークに対する
再提案の試行回数、1 始まり。同じマークに何度もヒントを試しても上書きされない）。
`ai-runs/<通常の tag>/` とは別ディレクトリ（アンダースコア始まりの
`"_repropose"` という固定 tag 名で、通常の `run`/`resynth` の tag と衝突しない）。
`run`/`resynth` のような呼び出し省略のキャッシュは無い
（1 回の repropose = 1 回のヒント入力なので、毎回呼ぶ）。

### 10.4 CLI

```
python3 bin/review_ai.py repropose --run <dir> --phase 2 --mark <id> \
    --hint "<人のヒント>" [--model sonnet] [--timeout 600] \
    [--max-thinking-tokens N] [--dry-run]
```

- `--dry-run` は `claude` を呼ばず、`{"dryRun": true, "idx", "part",
  "promptVersion", "images", "promptChars"}` を返す（マークの存在確認・scope
  検証・承認済みチェックは dry-run でも行う）。
- 通常実行の stdout は `{"ok", "newMarkId": <id> | null, "reason", "durationMs",
  "costUsd"}`（タイの自動対応付けが効いた場合は `"autoTiePairIds"` も付く）。
- **進捗は stderr に 1 行ずつ** `[repropose] <label> ...` の形式で出す
  （`start` → `calling` → `parsed` → `done`。UI サーバが子プロセスの stderr を
  tail して進捗表示に使う想定）。1 回の呼び出しは `claude -p` を 1〜2 回
  （検証エラー時の再試行込み）起動するだけなので、`calling`/`parsed`/`done`
  の間の粒度はこの単位（個々の attempt ごとには出さない）。
- 終了コード: マーク未検出・複数パート scope・承認済みへの再提案はすべて
  `AiError` で **2**（`bin/review_ai.py` の `main()` が共通で処理する）。
  それ以外（`ok: true`/`false` のどちらでも、呼び出し自体は正常に終わった場合）
  は **0**。`--limit-calls` は無い（1 回の呼び出しなので不要）。
- 所要時間の見込みは §2 の `run`/verify と同じオーダー
  （実測 1 スタック 300〜365 秒。ミニ unit は画像枚数が少し減るので同等かやや速い
  程度と見ておく）。UI サーバはタイムアウトを長めに（既定 600 秒、環境変数
  `REVIEW_AI_TIMEOUT` または `--timeout` で調整）取ること。

---

## 11. フェーズ1（構造: 拍子・調号・音部記号・小節数）

状態: 実装（2026-09-20）。上位仕様は [review-tool.md](review-tool.md) §6・§8「M1 の残課題」。
実装は `bin/review/ai_structure.py`（**`bin/review/ai.py` の部品を import して使うだけで、
`ai.py` 自体は変更しない**）・`bin/review/prompts/structure-verify-v1.md`。
CLI は `bin/review_ai.py`（`run --phase 1` / `resynth --phase 1` / `promote --phase 1`）・
`bin/review_ai_eval.py --phase 1`。テスト: `tests/review/test_ai_structure.py`
（`claude` の実呼び出しはしない。フェーズ2と同じスタブ方式）。

### 11.1 ユニット = 段（system）

フェーズ2の「ユニット=スタック（1小節×全パート）」に対し、フェーズ1は
**「ユニット=段（1システム×その段の全小節×全パート）」**。1 回の `claude -p` 呼び出しで
段全体の拍子・調号・音部記号・小節数をまとめて照合する（小節ごとに呼ぶと段の左右の
文脈——予告記号や小節数の数え上げ——が失われるため）。

`build_system_unit(ctx, sheet_no, system_no)`（`ctx` は `StructureAiContext`）が集める:

- `systemImage`: 段の切り抜き（`crops/ai/system-S-K.png`）。幅が 2400px を超えると
  `phase1/ai-runs/<tag>/context/system-S-K.png` に Lanczos 縮小コピーを作る
  （`review.ai.context_image_path` をそのまま再利用。フェーズ2の 1400px より大きい
  閾値にしてあるのは、段全体を 1 枚で見せる必要があり、小節ごとの記号を読める解像度を
  残したいため）。
- `stackImages`: その段の各小節の `crops/ai/stack-XXXX.png`（フェーズ2と同じ切り抜きを
  流用。パートごとの拡大画像は使わない——構造記号は音符ほど密でなく、スタック画像で
  足りるとの判断）。
- `parts[pid][idx]`: `Score.cell_content()` から取った `attributes`/`midAttributes`
  と `Score.cell_hash()`（**常に現在の `ctx.sc`——`base_path_for(run_dir, 1)` が解決する
  `manifest['source']['musicxml']`——から都度計算する**。フェーズ2の `ai.py` と同じ方針で、
  `cells.json` の `content`/`hash` フィールドは読まない）。
- `ruleMarks`: `phase1/marks.json` のうち `source:"rule"` で、この段の idx 範囲と
  重なるもの（`checks.phase1_checks` の r1-r4）。プロンプトに参考情報として渡す。

CAUTIONARY スタックは `.omr`→`cells.json` の対応付け段階で既に idx を持たない
契約なので、`build_system_unit` 側での特別扱いは不要（フェーズ2の
`build_stack_unit` と違い、PICKUP 判定も不要——段丸ごとが対象なので弱起の小節だけを
skip する理由がない）。

### 11.2 プロンプト（`structure-verify-v1`）

`bin/review/prompts/structure-verify-v1.md`。フェーズ2の `notes-verify-v2` と同じ
「verify」方式（現状の読み取りを見せて、画像と食い違う箇所だけ訂正させる）を構造情報に
適用したもの。渡す情報:

- 段全体の画像 + 小節ごとのスタック画像（§11.1）。
- **現在の XML の読み取り表**（`_measure_table_block`）: 小節ごと・パートごとに
  `attrs_line`（`review.ai.attrs_line` を再利用: `time=4/4[common] key=-3 clef=G2`
  の形）と `midAttributes`（`onset=4:C3` の形、無ければ「なし」）。
- **rule マークの要約**（`_rule_marks_block`）。
- 確認事項として明記していること: 段の途中・段末の予告拍子記号は**次の小節から有効**
  （予告の小節自体の `attributes.time` は変えない）、パートごとの音部記号の小節内・
  小節末の変更（次の小節・次の段の頭への予告を含む）、段の小節線の本数が XML の
  小節数と合うか。

出力 JSON（フェーズ2と同じく `extract_json_object` で頑健に取り出し、スキーマ検証、
不整合なら 1 回だけ再試行——`_run_structure_prompt_with_retry` は `ai.py` の
`_run_prompt_with_retry` と同じ形だが、検証関数 `validate_structure_result` は
フェーズ1のスキーマ用に新規実装）:

```json
{
  "measureCount": {"match": true, "observedCount": 4, "confidence": 0.9, "reason": "…"},
  "parts": {
    "P1": {"measures": {
      "7": {"verdict": "wrong", "confidence": 0.85, "reason": "…",
            "attributes": {"time": "3/4", "timeSymbol": null, "key": -3, "clef": "G2"},
            "midAttributes": []}
    }},
    "P2": {...}, "P3": {...}, "P4": {...}
  }
}
```

`verdict="ok"` は「現在の XML の読み取り（表に出したもの）が画像と一致する」の意味
（`attributes`/`midAttributes` 省略可）。`verdict="wrong"` は**その小節で有効な状態を
全部**（変わっていないフィールドも含め）書かせる——フェーズ2の CellContent の
「提案は自分の有効状態を自前で持つ」設計（review-tool.md §4.3）と同じで、部分差分ではなく
全体を書き直させることで、ツール側の合成ロジックを単純にしている
（`review_truth_marks.py` の `_proposal_content` と同じ思想）。

### 11.3 マーク合成（`synthesize_system_marks`）

`ai.py` を模した設計だが、フェーズ1固有の3種類のマークに分かれる（`review-tool.md` §4.2）。

**a) 小節数の不一致**（提案なし）: `measureCount.match=false` または
`observedCount != xmlCount`（`xmlCount = idxTo-idxFrom+1`）なら、`observedCount` が
多ければ `measure-split`（XML の小節が足りない=見落とした小節線がある）、
少なければ `measure-merge`（`checks.py` r4 と同じ語彙）。scope は段の全パート×全 idx
範囲。`phase1/marks.json` の `measure-split`/`measure-merge`/`measure-extra` 系 rule
マーク（r4）と同じ idx 範囲で重なれば `source:"ai+rule"` にし、カテゴリが一致すれば
確信度を上げ、食い違えば下げる（reason に両方の根拠を書く）。

**b) 拍子（スタックマーク優先）**: ある idx で、その idx に存在する**全パート**が
「`time`/`timeSymbol` だけ」同じ新しい値に食い違っていれば（`review_truth_marks.py`
の `stackable` 判定と同じロジック）、1 件のスタックマーク（`scope.parts`=全パート）に
まとめる。提案は**各パート自身の** CellContent の `attributes.time`/`timeSymbol` だけを
差し替えたもの（**必ずそのパート自身の diff を使う**——実装当初、代表パートの
attributes 全体を全パートに使い回してしまい、他パートの `key`/`clef` まで上書きする
バグがあった。テストで検出・修正済み）。

rule との統合は数値で交差確認する: `checks.py` r1/r2 が同じ idx に
`category="time-signature"` の rule マークを出していれば、**AI が提案した新しい拍子の
合計拍数（4分音符換算）が、その idx で実際に埋まっている拍数（`Score.fill_status` の
`actual`）のどれかと一致するか**を見る（`_time_signature_rule_agreement`）。一致すれば
「既存の音符がそのままぴったり新しい拍子に収まる」という強い裏付けなので
`source:"ai+rule"`・確信度を上げる。一致しなければ `source:"ai+rule"` のまま
（同じセルに両方が反応したことに変わりはないため）確信度を下げ、reason に両方の
数値を書く（例: 「rule指摘(...)と数値が一致しない(要確認)」）。全パート同じ変更に
ならない（一部パートだけ食い違う、または新しい値がパートごとに違う）場合はスタック化
せず、c) と同じパート別セルマークになる。

rule マーク（時刻不一致 r1/r2）があるのに AI が該当パート・idx を全部 `verdict="ok"`
と判定した場合は、`disagreements` に積む（`{"ruleMarkId","part":"ALL","idx","aiReason"}`）。
`promote` がその rule マークに `aiDisagrees: true`/`aiDisagreements` を付ける
（rule マークは残す。フェーズ2と同じ約束）。

**c) 音部記号・調号（パート別セルマーク）**: 上記スタック化から外れた diff は
すべてパート別のセルマークになる。`category` は `_category_for`（`time-signature` >
`key-signature` > `clef` の優先順）。`clef` フィールドまたは `midAttributes` が
変わるとき（`needs_repitch`）は音高の付け替えが要る:

```python
from review.repitch import reclef_cell
```

が import できれば `reclef_cell(ctx.sc, part_id, idx, new_attributes, new_mid_attributes)`
を呼び、返ってきた `content`（五線上の位置を保ったまま音名を再計算したもの）をそのまま
提案にし、`evidence.repitch: true` を付ける。**import できない場合、または
`reclef_cell` が例外を投げた場合**（1 セルの失敗で run 全体を止めないため、この関数
呼び出しは try/except で囲ってある）は、「`attributes`/`midAttributes` だけ差し替え・
`voices` は現状のまま」にフォールボックし、`evidence.repitch: false` を立て、reason に
その旨の注記を追記する。`key` だけが変わるとき（`clef`/`midAttributes` は不変）は
音高の意味（`step`+`alter`+`octave`）自体は変わらない（MusicXML の `<alter>` は
記譜のための臨時記号ではなく実際の変化量そのものなので、調号だけの変更は
CellContent の `pitches` に影響しない）ため `needs_repitch=false`、常に
attributes-only の差し替えで正しい（`evidence.repitch` は付けない）。

`checks.py` は clef/key を検知するルールを持たないため、これらのマークは常に
`source:"ai"`（`ai+rule` にはならない）。

**unreadable**: `verdict="unreadable"` の (part, idx) は `category:"other"`・
`proposal:null` のマークになる（フェーズ2と同じ、見落としを可視化するため）。

### 11.4 保存先・キャッシュ・resynth・promote

```
<run>/phase1/ai-runs/<tag>/
  raw/system-S-K.json        プロンプト・生出力・解析結果・所要時間・usage/cost・attempts[]
  context/system-S-K.png     縮小したコンテキスト画像（キャッシュ）
  marks.json                 {"version":1,"phase":"structure","marks":[...],"disagreements":[...]}
  meta.json                  モデル・プロンプト版・対象 systems・合計時間/コスト/呼び出し回数
```

`raw/system-S-K.json` の `cellHashes` はその段の全 (part, idx) の `Score.cell_hash()`
をキャッシュ署名に含む（1つでもフェーズ1確定などでベースが変われば再呼び出しになる）。
`run`/`resynth`/`promote`/tag 設定の食い違い検出（`_ensure_tag_config_matches`）・
id 採番（`MarkIdAllocator`、`p1-{idx:04d}-{part|ALL}-a{n}`）は §5・§5.1 の
フェーズ2版と同じ設計（コードは重複させたが、意味論は共通）。`promote --phase 1` は
`phase1/marks.json` に反映する（`phase2/marks.json` は一切触らない）。

### 11.5 CLI

```
python3 bin/review_ai.py run --run <dir> --phase 1 \
    [--idx 5-8,12 | --systems 1:2,1:3] --model sonnet --tag NAME \
    [--dry-run] [--limit-calls N] [--timeout 600] [--jobs N] [--prompt-version v1]

python3 bin/review_ai.py resynth --run <dir> --phase 1 --tag NAME

python3 bin/review_ai.py promote --run <dir> --phase 1 --tag NAME

python3 bin/review_ai_eval.py --run <dir> --tag NAME --truth truth.json --phase 1 \
    [--idx 0-12] [--out eval.json]
```

`--idx` はフェーズ1では「その idx を含む段」に丸められる（`systems_for_idxs`）。
`--systems`（`sheet:system` のカンマ区切り、範囲は `1:2-4` の形）が指定されればそちら
優先。フェーズ2専用のオプション（`--mode`/`--guides`/`--no-tie-pairing`）はフェーズ1
では無視される。`--prompt-version` は共通のオプションだが選べる値がフェーズごとに違う
（フェーズ1は `v1` のみ）。フェーズ2の既存の挙動・CLI 出力は変えていない。

### 11.6 採点（`review_ai_eval.py --phase 1`）

正解ファイルは音符フェーズと同じ形式（`{"cells": {"P3:7": CellContent + certainty}}`）
だが、**`attributes`/`midAttributes` だけを見る**（`voices` は比較しない）。
`evaluate_structure` が `review.ai_structure` の `StructureAiContext`/`Score` を使って
現状と正解を比べ、検出率・誤マーク率・完全一致率（提案の `attributes` と
`midAttributes` が正解と完全一致。`midAttributes` の比較は `index` フィールドを
無視する——review-data-marks.md §2.2 と同じ規約）・部分一致率（`attributes` の4項目
+ `midAttributes` の一致、計5項目のうち一致した割合）を出す。出力・カテゴリ/パート/
certainty別内訳・stdout の Markdown 形式は音符フェーズの `evaluate`/`build_report` と
共通の関数（`summarize`/`breakdown_by`/`render_summary_markdown`/`render_rows_markdown`）
をそのまま使う。`tieOnlyMismatchCount` は常に0（構造フェーズにタイの概念はない）。
