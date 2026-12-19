# 校正レビュー: CellContent / marks.json / decisions.jsonl / 適用エンジン

状態: M0 の B パート実装に合わせて確定（2026-09-19）。
上位仕様は [`review-tool.md`](review-tool.md)。ここはその §4（データモデル）・§5（適用エンジン）を
実装できる粒度まで書き下したもの。切り抜き・座標・機械チェック側は
[`review-data-cells.md`](review-data-cells.md)（A パート）。

実装: `review/score.py`（楽譜モデル）、`review/convert.py`（変換器）、
`review/apply.py`（適用エンジン）、`review/excerpt.py`（抜粋）、
`review/repitch.py`（音高の付け替え → §12）、`bin/review_apply.py`（CLI）。
Python 3.8・stdlib のみ。
テスト: `tests/review/test_score.py` `test_convert.py` `test_apply.py` `test_excerpt.py`
`test_repitch.py`。

```
python3 -m unittest discover -s tests/review -p "test_*.py"
```

---

## 1. 用語と不変条件

- **idx** = パート内の小節の文書順 index（0 始まり）。`<measure number>` は重複しうるので識別に使わない。
- **セル** = `(パート id, idx)`。文字列表現は `"P3:7"`。
- **ベース** = そのフェーズの入力 XML。**apply はベースを書き換えない純関数**。
- フェーズ 1 のベース = `manifest['source']['musicxml']`（実行ディレクトリからの相対パス。古い manifest は
  リポジトリルートからの相対パス。解決規則は [review-data-cells.md](review-data-cells.md) の manifest.json の節）。
  フェーズ 2 のベース = `<run>/phase2/base.musicxml`。

```
runs/<book>/<run>/
  manifest.json
  cells.json
  crops/
  phase1/  marks.json  decisions.jsonl  ai-raw/
  phase2/  base.musicxml  marks.json  decisions.jsonl  ai-raw/
  corrected.musicxml          常に 1 ファイルを上書き（tmp -> rename）
```

---

## 2. CellContent（イベント列）

セル 1 個の「鳴る内容」。AI は MusicXML を書かず、この形で提案する。

```jsonc
{
  "attributes": {                 // 小節頭（onset 0、先頭 <attributes> 適用後）で有効な状態を常に全部書く
    "time": "3/4",                // "<beats>/<beat-type>"。不明なら null（直前から引き継ぐ）
    "timeSymbol": "common",       // <time symbol>。無ければ null
    "key": -3,                    // <fifths>（int）
    "clef": "C3"                  // sign + line。"G2" "C3" "F4"。<clef-octave-change> があれば "G2(-1)"
  },
  "midAttributes": [              // 小節途中の attributes 変更（主に音部記号）
    { "onset": "2", "index": 6, "clef": "G2" }
  ],
  "voices": {                     // <voice> の値をキーに、そのパートのイベント列
    "1": [
      { "onset": "0",   "dur": "1/2", "type": "eighth", "dots": 0, "pitches": ["Bb3"] },
      { "onset": "1/2", "dur": "1/2", "type": "eighth", "dots": 0,
        "pitches": ["Eb3","Bb3"], "tie": { "Eb3": "start", "Bb3": "stop+start" } }
    ]
  }
}
```

### 2.1 イベント（`voices[v][i]`）

| キー | 型 | 意味 |
|---|---|---|
| `onset` | 分数文字列 | 小節頭からの位置。**4 分音符 = 1**。`"0"` `"3/2"` `"11/4"` |
| `dur` | 分数文字列 | 音価（4 分音符単位）。装飾音は `"0"` |
| `type` | str / null | `<type>` の値（`"16th"` `"eighth"` …）。全休符など `<type>` が無い音符は null |
| `dots` | int | `<dot>` の数 |
| `pitches` | list[str] | 和音は低い方から**文書順**。`step + 臨時記号 + octave`（`"Eb3"` `"F#4"` `"Ebb3"` `"A##4"`）。**`[]` は休符** |
| `tie` | dict | 音名 -> `"start"` / `"stop"` / `"stop+start"`。無ければキーごと省略 |
| `tuplet` | str | `"3:2"`（actual:normal）。無ければ省略 |
| `tupletNormal` | str | `<normal-type>`。無ければ省略 |
| `grace` | true | 装飾音（カーソルを進めない） |
| `measureRest` | true | `<rest measure="yes">` |
| `hidden` | true | `print-object="no"` |

- 1 イベント = 1 つの「発音の束」。`<chord/>` の音符は親イベントの `pitches` に merge される
  （`tools/dump_mxl.py` の display line と同じ扱い）。
- `onset` は「小節頭で 0 に戻るカーソル」で測る。カーソルは非和音・非装飾の音符/休符で進み、
  `<backup>` / `<forward>` で直接動き、`<chord/>` と `<grace/>` では動かない。
- イベント列は `onset` 昇順（同値なら文書順）。

### 2.2 `midAttributes`

小節の途中（最初の note/backup/forward より後ろ）に現れる `<attributes>`。
`onset` に加えて **`index`**（その `<attributes>` より前にある音符グループの数）を持つ。
`onset` だけでは位置が決まらないことがある（小節末で `<backup>` してから音部記号を置く出力が実在する:
`P4` idx 12）ので、位置の確定に `index` を使う。AI の提案では省略してよく、その場合は `onset` で位置を決める。

### 2.3 保たないもの

CellContent は **鳴る音だけ**を表す。スラー・アーティキュレーション・強弱・テキスト・連桁・符幹・
`<accidental>`・`default-x` などは入らない（仕様 §1 の「v1 の対象外」）。
これらは **最小編集**（§6.2）のときだけ元の XML に残る。作り直しでは失われる。

---

## 3. セルのハッシュ（`baseHash`）

`Score.cell_hash(part_id, idx)` = **正規化した `<measure>` の直列化の sha1**（16 進 40 文字）。

正規化の定義（`review.score.canonical_measure_element`）:

1. **空白だけの `text` / `tail` を落とす**（インデントの違いを無視する）
2. **レイアウト専用の要素 `<print>` を落とす**（子孫も含めて）
3. **レイアウト専用の属性を落とす**: `default-x` `default-y` `relative-x` `relative-y` `width`
4. **`<measure>` 自身の `number` 属性を落とす**。`implicit` は残す
5. **コメント・処理命令を落とす**
6. 直列化時に**属性を名前順**に並べる

したがって:

- **出る**: 音高・臨時記号・音価・付点・タイ・連符・声部・`<attributes>`・`<direction>`・`<barline>`・
  `<slur>` などの変化、`implicit` 属性の変化
- **出ない**: インデント、属性の並び、`<print>`、座標属性、コメント、**小節番号**

`number` を外すのは、それが**セルの内容ではなくラベル**だから。
フェーズ 1 で小節の分割/結合を承認して freeze し直すと、以降の小節の `number` は全部振り直される。
`number` がハッシュに入っていると、内容がまったく変わっていないセルのフェーズ 2 提案まで
「期限切れ」になってしまい、「**対象セルの内容が変わったものだけ期限切れ**」（上位仕様 §3）という
意図から外れる。

子孫の `number` 属性（`<beam number>` `<slur number>` `<tuplet number>` `<clef number>`
`<lyric number>` など）は意味を持つので**残す**。落とすのは `<measure>` 自身のものだけ。

なお、フェーズ 1 で**内容が変わったセル**（例: `<time>3/4</time>` が入った idx 7）のハッシュは
当然変わる。そのセルに掛かるフェーズ 2 の提案は期限切れになり、そのセルだけ AI を再実行する
——これが仕様どおりの振る舞い。

---

## 4. marks.json

```jsonc
{
  "version": 1,
  "phase": "structure" | "notes",
  "marks": [ { …マーク… } ]
}
```

マークは上位仕様 §4.2 のとおり。適用エンジンが読むのは次のキー:

| キー | 使い道 |
|---|---|
| `id` | 決定ログとの突き合わせ。report のキー |
| `scope.parts` | 対象パート id の配列 |
| `scope.from` / `scope.to` | idx 範囲（両端含む）。`to` を省くと `from` と同じ |
| `baseHash` | `{"P3:7": "sha1…"}`。1 つでも合わなければ**適用せず** report の `stale` に入る |
| `proposal.measures` | `{ "P3": [CellContent, …] }`。パートごとに **k 個**の小節で `[from..to]` を置換。null なら提案なし |

- `proposal.measures` にそのパートが無ければ、そのパートは置換しない（部分承認が成立する）。
- `baseHash` の**値**は「そのマークを作ったときのベース」のハッシュ。本番の marks.json には
  実際の sha1 が入る。リポジトリのテストフィクスチャ（`tests/review/fixtures/marks-*.json`）だけは
  値を `null` にしてあり、テストが「適用先のベース（生ベースか freeze 後か）」から計算して埋める
  （固定値を焼くと 2 フェーズ通しのテストが書けないため）。
- `k = len(proposal.measures[pid])`。`k == 1 かつ from == to` が通常のセル修正、
  `k == 2` が小節の分割、`k == 0` が削除、`from < to` が結合。
- `category` `confidence` `reason` `evidence` `source` `supersedes` は UI とレポート用で、適用には効かない。

### 4.1 `source: "hint"` と `supersedes`（M3、ヒント付き再提案）

`bin/review_ai.py repropose`（実装 `review.ai.repropose`）が 1 セル分の新しいマークを
`phase2/marks.json` に**追記**したもの。仕様は [review-ai.md](review-ai.md) の
「ヒント付き再提案」節。ここでは適用エンジン・レポート側から見た形だけをまとめる。

```jsonc
{
  "id": "p2-0007-P3-h1",              // p2-{idx:04d}-{part}-h{n}。n は既存の hint マークの最大 + 1
  "source": "hint",
  "supersedes": "p2-0007-P3-r1",      // 再提案の元になったマークの id（消さない）
  "evidence": {
    "hint": "3拍目の最後はEナチュラル",  // 人のヒント本文（最優先の情報として渡した）
    "model": "sonnet",
    "promptVersion": "notes-repropose-v1",
    "originalMark": "p2-0007-P3-r1",  // supersedes と同じ値
    "crop": "crops/ai-guides/cell-0007-P3-C3.png"
  },
  "proposal": { "measures": { "P3": [ /* CellContent 1 個 */ ] } }
}
```

- **元マークは消えない**。適用エンジン・レポートの両方から見て、`supersedes` で
  参照されるだけの独立したマーク。同じセルに 2 つのマークが並存するので、
  両方を同時に承認することはできない（上位仕様 §4.4、UI が止める）。
- 対象は 1 パート × 1 小節（`scope.parts` が 1 個、`from == to`）のマークだけ。
  スタックスコープ（複数パート）は再提案の対象外（`AiError`）。元マークは
  `proposal` が無い `rule` マークでもよい（パートと idx さえ決まればよい）。
- 元マークが `approved`（決定ログの最後の action が `approve`）なら再提案は
  `AiError` で拒否される（重なりになるため）。
- 再提案の結果、提案が現状の CellContent と `diff_cell_content` で無差先（差分なし）
  になった場合はマークを作らない（`newMarkId: null` を返す。決定ログにも何も書かない）。
- 小節線をまたぐタイの自動対応付け（review-ai.md §4.1 の `pair_boundary_ties`）は
  この 1 マークの追加に対しても効く。隣のセル（`idx±1`）に既存の `ai`/`ai+rule`
  マークがあれば、そのマークの `proposal` を書き換えてタイを合わせる
  （逆に、新しい hint マーク自身が「隣のセルの既存マーク」として扱われることもある）。
- `repropose` は decisions.jsonl に何も書かない（マークを追加するだけ）。

---

## 5. decisions.jsonl

追記のみの JSON Lines。

```jsonl
{"ts":"2026-09-20T10:11:12Z","mark":"p2-0007-P3-a1","action":"approve"}
{"ts":"2026-09-20T10:11:40Z","mark":"p2-0008-P2-a1","action":"reject","note":"付点ではなくスタッカート"}
{"ts":"2026-09-20T10:12:05Z","mark":"p2-0007-P3-a1","action":"reset"}
```

`action` は `approve` / `reject` / `manual` / `reset`。
**畳み込み**（`review.apply.fold_decisions`）は「そのマークの最後の action」を現在状態にする:

| action | 状態 |
|---|---|
| `approve` | `approved` |
| `reject` | `rejected` |
| `manual` | `manual`（要手修正） |
| `reset` | `pending`（未決） |

ログに出てこないマークは `pending`。未知の action は無視する。
Undo は `reset` を追記するだけ（承認ゼロと同じ出力に戻る）。スナップショットは持たない。

---

## 6. 適用エンジン

```python
from review.apply import apply
tree, report = apply(base_path, marks, decisions)      # ベースは読むだけ
```

### 6.1 手順

1. **承認済みを抽出**する（`fold_decisions` が `approved` にしたマークだけ）。
2. **`baseHash` を検証**する。1 セルでも合わなければ適用せず `report['stale']` に入れる。
3. **重なりを検査**する。承認済みマークが同じセルを 2 件以上掴んでいたら `report['conflicts']` と
   `report['errors']` に入れ、**その組のマークはどれも適用しない**。
4. 提案の音価が現在の divisions で整数にならなければ、そのパート全体の **divisions を整数倍**する
   （§6.3）。
5. パートごとに、マークを **`from` の大きい方から**処理して `[from..to]` を k 個の小節で置換する
   （k≠1 があっても手前の idx がずれない）。k==1 かつ from==to なら**最小編集**（§6.2）、
   それ以外は作り直して `<print>` `<barline>` `<direction>` を引き継ぐ。
6. **attributes を正規化**する（§6.4）。
7. **検証**して `report` に入れる（§6.5）。
8. 呼び出し側が `review.score.write_tree_atomic` で原子的に書き出す（tmp -> rename）。

### 6.2 最小編集と作り直しの切り替え

`convert.edit_measure(measure, content, divisions)` が、現状のイベント列と提案のイベント列を
声部ごとに **編集距離（DP）**で突き合わせる。1 組あたりのコスト:

| 関係 | コスト |
|---|---|
| 完全一致 | 0 |
| 音高が同じで onset だけ違う（音価・タイ等は同じ） | 1 |
| 音高が同じ（音価・タイ等が違う） | 2 |
| onset と音価が同じ（音高が違う） | 3 |
| onset だけ同じ | 4 |
| それ以外 | 6 |
| 挿入 / 削除 | 各 4 |

音高一致を onset 一致より安くしてあるので、「16 分を 1 個足して後続がずれる」提案は
**1 個の挿入 + 6 個の onset 書き換え**に落ち、全体を書き換える解にはならない。

**切り替え基準**: コスト 2 以下で対応が付いたイベント（= 音高が同じ = 同じ音符と見なせる）の数を
`kept` とし、`kept * 2 < max(新イベント数, 旧イベント数)` なら**作り直し**。
`midAttributes` が変わるときも作り直し。それ以外は最小編集。

- **最小編集**では、変わらない音符の `<slur>` `<articulations>` `<beam>` `<stem>` `<lyric>` や、
  小節の `<direction>` `<print>` `<barline>` がそのまま残る。書き換えた音符には
  `<pitch>` `<duration>` `<type>` `<dot>` `<tie>` `<tied>` `<accidental>` `<time-modification>` だけ手を入れる。
  最後に `<backup>` / `<forward>` を張り直す。
- **作り直し**では、元の小節から `<print>`（先頭へ）・`<barline>`（末尾、`location="left"` は先頭へ）・
  `<direction>`（元の onset に一番近い位置へ）を引き継ぎ、それ以外の装飾は失われる。
- **変更が 1 つも無ければ小節にはまったく触らない**（元の複製をそのまま返す）。
  これが「承認ゼロならベースとバイト一致」の土台。

`edit_measure` は `(new_measure, changes)` を返す。`changes` の各要素:

```python
{"kind": "modify" | "insert" | "delete" | "rebuild",
 "voice": "1", "onset": "9/4", "pitches": ["G3"],
 "notes": [<note> の Element, …]}      # UI の色付け用
```

`review.convert.colorize(changes)` でその `<note>` に `color="#C2410C"` が付く
（OSMD は `<note color>` を符頭・符幹・連桁・タイまで反映する。`<time color>` は効かない）。

### 6.3 臨時記号の付け方

`build_measure` / `edit_measure` は、CellContent には無い `<accidental>` を次の規則で決める。

- 小節の全イベントを `(onset, voice)` 順に歩き、**`(音名, オクターブ)` ごと**に「今有効な alter」を持ち回る。
  初期値は調号（`attributes.key`）。
- 音符の alter が有効値と違えば `<accidental>` を付け、有効値を更新する
  （`-2`→`flat-flat`、`-1`→`flat`、`0`→`natural`、`1`→`sharp`、`2`→`double-sharp`）。
  同じ和音内の同音は先頭だけに付く。
- **最小編集では、書き換えた音符と挿入した音符にしか手を入れない**。
  音高を変えた結果、後続の変えていない音符の臨時記号が理屈に合わなくなる場合がありうる（既知の制約）。

### 6.4 divisions の掛け直し

提案の `onset` / `dur` が現在の divisions で整数の `<duration>` にならないときは、
そのパートの `<divisions>` と **すべての `<duration>`（note / backup / forward）を同じ整数倍**する。
倍率は必要な分母の最小公倍数。`report['divisionsScaled']` に `{"P4": 5}` のように出る。
他のパートは触らない。

### 6.5 attributes の正規化（提案同士を順序非依存にする仕組み）

各小節について **「望ましい開始状態 D」** を決める:

- **置換されたセル** … 提案の `attributes`（`time` / `timeSymbol` / `key` / `clef`）。
  null のフィールドは直前の終了状態から引き継ぐ。`divisions` は常に引き継ぎ。
- **未変更セル** … ベースでのそのセルの onset 0 状態。

パートを先頭から歩き、直前セルの終了状態 P（= その D に `midAttributes` を畳み込んだもの）と
D を比べて、**違うフィールドだけ**を先頭 `<attributes>` に出す。
子要素の順序は MusicXML の規定どおり **divisions → key → time → clef**。
`<staff-details>` など他の子要素はそのまま残し、規定順に並べ直す。出すものが何も無ければ
`<attributes>` 自体を消す。

**未変更セルで、直前の終了状態も望ましい開始状態もベースと同じなら、その小節には一切触らない。**
これにより:

- 承認ゼロなら出力はベースと**バイト一致**する（mvt1 p1-4 で確認済み）。
- 「idx 7 の全パートを 3/4 にする」スタックマーク 1 件だけで、idx 8 の頭に元の
  `<time symbol="common">4/4</time>` が自動で戻る（idx 9 以降は触られない）。
- 承認の順番を変えても出力は同一になる（提案は自分の有効状態を自前で持ち、
  `<attributes>` の出し入れはこの walk だけが決めるため）。

### 6.6 freeze

```python
from review.apply import freeze
tree, report = freeze(run_dir)          # <run>/phase2/base.musicxml を書く
```

フェーズ 1 の承認を適用し、**小節番号を振り直す**。規則は全パート共通:

- idx 0 が `implicit="yes"`（弱起）なら `number="0"`、そうでなければ `"1"`
- 以降は直前 +1 の連番

### 6.7 report

```jsonc
{
  "base": "…/korngold_quartet.musicxml",
  "applied": ["p1-0007-stack-s1"],                  // 実際に適用したマーク id
  "stale":   [{"mark": "…", "cells": [{"cell":"P2:8","expected":"…","actual":"…"}]}],
  "conflicts":[{"cell": "P3:8", "marks": ["a","b"]}],
  "skipped": [{"mark": "…", "reason": "no-proposal"}],
  "errors":  ["同じセルに掛かる承認が 1 件あります（どれも適用しません）"],
  "warnings":["p1-0007-stack-s1: P3 idx 7 は OVERFULL（expected=3 actual=4）"],
  "changes": {"p2-0005-P2-n1": [{"part":"P2","kind":"modify","voice":"1",
                                 "onset":"9/4","pitches":["Gb4"],"notes":1}]},
  "divisionsScaled": {"P4": 5},
  "fillStatus": {"OK": 159, "UNDERFULL": 65, "OVERFULL": 36},   // スコア全体の内訳
  "measureCounts": {"P1": 65, "P2": 65, "P3": 65, "P4": 65}
}
```

検証（`warnings` / `errors`）:

- 全パートの小節数が一致しているか（違えば warning）
- **置換したセル**が拍子を満たすか（満たさず、かつ `implicit` でなければ warning）。
  スコア全体の内訳は `fillStatus` に数だけ出す（ベースは元々 100 セル以上が過不足なので、
  全件を warning にはしない）
- 出力が整形式か（再パースして確かめる。失敗すれば error）

### 6.8 直列化

`review.score.serialize_tree(tree)` が **XML 宣言と DOCTYPE を保って**書き戻す
（ElementTree は DOCTYPE を落とすので、読み込み時に root 要素の手前を文字列として取っておき、
書き出し時に前置する）。あわせて:

- **コメントを残す**（`ET.TreeBuilder(insert_comments=True)` で読む。この出力はパートの各小節の手前に
  区切りコメントがある）
- 空要素の書き方を原文に合わせる（**属性があれば `<tag …></tag>`、無ければ `<tag/>`**）
- 未変更部分の空白は読み込んだまま。書き換えた小節だけ、新しく作った要素にインデントを入れる

---

## 7. 拍の過不足（`fill_status`）

`Score.fill_status(part_id, idx)` は `tools/dump_mxl.py` と同じ判定
（`tests/review/test_score.py` が全セルで一致を確認している）。

```python
{"status": "OK" | "UNDERFULL" | "OVERFULL" | "UNKNOWN",
 "expected": "3",        // 拍子から出る 4 分音符単位の長さ（3/4 -> "3"）。時値不明なら null
 "actual":   "23/8"}     // 判定を決めた声部の合計
```

- 声部ごとに「非和音・非装飾の音符/休符の `dur` の合計」を出し、
  どれかが超えていれば OVERFULL、どれかが足りなければ UNDERFULL、全部ぴったりなら OK。
- `actual` は判定を決めた声部の合計（OVERFULL なら最大、UNDERFULL なら最小、OK なら `expected`）。
- 拍子がまだ立っていなければ `UNKNOWN`（`expected` は null）。
- **弱起（`implicit="yes"`）は UNDERFULL になるのが正常**。呼び出し側で除く。

---

## 8. 抜粋（excerpt）

```python
from review.excerpt import excerpt
xml = excerpt(score_or_tree, ['P1','P2','P3','P4'], 5, 8,
              clean=True, part_names=['Vn1','Vn2','Va','Vc'])
```

- 単独で描画できる `score-partwise` の**文字列**を返す。
- 先頭小節の元の `<attributes>` を外し、**onset 0 時点で有効な divisions → key → time → clef** を
  この順で合成して入れる（合成しないと OSMD はハ長調・4/4・ト音記号で描いてしまう）。
  `<staff-details>` など他の子要素は残す。
- `<print>` は**常に**落とす（元のページ割りを持ち込まない）。
- `clean=True` で `default-x` `default-y` `relative-x` `relative-y` `width` を剥がし、
  `<lyric>`（**Audiveris はページ下端の文字を歌詞として音符に付ける**。p.1 Cello m.12 に実例）・
  `<harmony>` `<figured-bass>` `<direction>` `<sound>` を落とす。
- `part_names` はリスト（`parts` と同じ並び）でも dict でもよい。指定が無ければ元の `<part-name>`。
- 小節途中の音部記号変更はそのまま残る。

---

## 9. CLI

```
python3 bin/review_apply.py apply   --run <dir> --phase {1,2}
python3 bin/review_apply.py freeze  --run <dir>
python3 bin/review_apply.py excerpt --xml FILE --parts P1,P2 --from 5 --to 8 [--clean] [--part-names Vn1,Vn2]
python3 bin/review_apply.py preview --run <dir> --phase 2 --mark ID [--part-names …] [--color #C2410C] [--no-clean]
python3 bin/review_apply.py cell    --xml FILE --part P3 --idx 7
```

- `apply` は `<run>/corrected.musicxml` を上書きし、report を JSON で stdout に出す。
- `freeze` は corrected を書いてから `<run>/phase2/base.musicxml` を書く。
- `preview` は `{"before": …, "after": …, "changes": …}`（standalone XML。`after` は変更音符に色）
  を JSON で出す。**提案の無いマーク**（`proposal: null`。機械チェックのみ・`structure-suspect`）
  は `apply` に掛けず、`after: null`・`changes: []` を返す（M3。以前は「提案後」に変化の無い
  `before` と同じ XML を返していた——実害は無いが UI 実装者から誤解を招くと報告があった）。
- `cell` は CellContent・ハッシュ・`fillStatus`・前後の有効状態を JSON で出す。
- `excerpt`/`preview` の `--part-names` は、**位置対応**（`Vn1,Vn2,Va,Vc`。`parts`/`scope.parts`
  と同じ並びで zip する）に加えて、**id 対応**（`P1=Vn1,P3=Va`。`=` を含むトークンがあれば
  この形式と判定する）も受け付ける（M3）。id 対応は一部のパートだけ指定してもよく、
  scope の並びに依存しない。`--part-names` を省略したときの既定（manifest の parts から
  `{id: name}` を作る）はもともと id 対応の dict だったので、この追加で明示指定でも
  同じ形式が使えるようになった。位置対応の既存の挙動（`excerpt(..., part_names=[...])`）は変えない。
- 終了コード: 0 = 正常、1 = 使い方の誤り、2 = report に `errors` がある。

---

## 10. 既知の制約

1. **単一譜表・単一スタッフのパートだけ**を想定する。`<clef number>` は無視し、1 つ目の音部記号だけを
   有効状態に持つ。移調楽器（`<transpose>`）も CellContent には入らない（XML には残る）。
2. **和音に同じ音名が 2 つある**とき（Audiveris が出すことがある）、`tie` は音名キーの dict なので
   音符ごとの区別が付かない。`pitches` の重複そのものは往復する。
3. **作り直しでは装飾（スラー・アーティキュレーション・連桁・歌詞）が失われる**。
   v1 の対象は「鳴る音」なので許容する。必要なら MuseScore で足す。
4. **臨時記号は書き換えた音符にしか付け直さない**（§6.3）。
5. `<unpitched>` は `pitches` に `"?"` として入り、書き戻すと通常の音符にならない（打楽器は対象外）。
6. 連桁（`<beam>`）は新しく作らない。作り直した小節は連桁なしで出るので、UI 側は OSMD の
   `autoBeam` を使う。
7. `k != 1` の置換で新しくできる小節の `number` は `元の番号 + j` を仮に振るだけ。
   正しい番号は freeze の振り直しで付く。
8. 置換範囲の途中にあったコメントなどの非小節要素は落ちる（範囲の先頭の手前にあるものだけ残す）。

---

## 11. 書き出し（M3: `manual-todo.md` / `report.json` / `report.md`）

実装 `review/report.py`（読むだけ）、CLI `bin/review_export.py`。仕様は上位仕様
[review-tool.md](review-tool.md) §8（M3）。

```
python3 bin/review_export.py --run <dir> [--out-dir <dir>]
```

`phase1`/`phase2` それぞれの `marks.json`・`decisions.jsonl`・`manifest.json`・
（あれば）`phase2/base.musicxml` を読み、`<dir>`（既定 `--run` 直下、`--out-dir` 指定で
そちら）に 3 ファイルを書く。実行ディレクトリ自体は一切書き換えない。

### 11.1 `report.json`

```jsonc
{
  "generatedAt": "2026-09-20T10:00:00Z",
  "run": "runs/korngold_quartet/p1-4",
  "markCount": 153,
  "totals": {"count": 153, "approved": 5, "rejected": 0, "manual": 0, "pending": 148},
  "approvalRate": 1.0,                    // 承認 / (承認+拒否+要手修正)。分母 0 なら null
  "aiProposed": {"count": 28, "approved": 0, "rejected": 0, "manual": 0, "pending": 28},
  "aiProposedApprovalRate": null,         // source in (ai, ai+rule, hint) に限った承認率
  "byPhase": { "structure": {…}, "notes": {…} },
  "byCategory": { "pitch": {…}, "tie": {…}, … },   // 仕様 §4.2 の全カテゴリが 0 件でも載る
  "bySource": { "rule": {…}, "ai": {…}, "ai+rule": {…}, "hint": {…} },
  "byConfidenceBand": { "<0.5": {…}, "0.5-0.8": {…}, ">=0.8": {…}, "unknown": {…} },
  "notes": [ {"phase": 2, "mark": "p2-0006-P2-a1", "action": "reject",
              "note": "スタッカートだった", "ts": "…"} ]
}
```

- 各集計バケツの形は共通: `{"count", "approved", "rejected", "manual", "pending"}`。
  マークの現在状態は `review.apply.fold_decisions` の畳み込み（未決なら `pending`）。
- `byPhase` のキーはマーク自身の `"phase"` フィールド（`"structure"`/`"notes"`）。
- `aiProposed`/`aiProposedApprovalRate` は「AI が提案を作ったマーク」
  （`source` が `ai`/`ai+rule`/`hint`。`rule` 単独は含まない）に絞った同じ集計。
  これが人の目による精度の実測値（上位仕様 §1・M1 の go/no-go と対になる本番の数値）。
- `notes` は decisions.jsonl の `note` フィールドが付いた行を phase1/phase2 通して集めたもの。
- `report.md` は同じ内容を Markdown の表にしたもの（`render_report_markdown`）。

### 11.2 `manual-todo.md`

phase1/phase2 のマークのうち、次の 3 種類をページ→段→小節→パートの順に並べた
チェックリスト（`review.report.compute_manual_todo` → `render_manual_todo_markdown`）。

| バケツ | 条件 |
|---|---|
| `manual`（要手修正） | 決定の現在状態が `manual` |
| `rejected-flagged`（拒否×機械チェック未解決） | 現在状態が `rejected` **かつ** 同じセルに `rule`/`ai+rule` 出所の別マークがあり、それがまだ `approved` になっていない（＝機械チェックの指摘が解消されていない） |
| `pending`（未決） | 現在状態が `pending`（決定ログに一度も登場しない、または最後が `reset`） |

`approved` のマークは（機械チェックが残っていても、それ自体は）一覧に出さない。
スタックスコープのマーク（`scope.parts` が複数）は、掛かるセル × パートの数だけ行に展開する。

1 行 = 1 マーク × 1 セル:

```
- [ ] [未決] p.1 段 2 m.7(idx 7) Viola — pitch — 理由の本文 — メモ: 決定に付いたノート
```

- ページ番号は manifest の `sheets[].sheet`、段番号は `systems[].system`
  （`systems[].idxFrom <= idx <= idxTo` で引く）。
- 小節番号は **freeze 後の `number`**（弱起 = 0。`phase2/base.musicxml` から読む。
  無ければ `?`）と **idx** の両方を書く（MuseScore 上の小節番号と、ツール内部の
  識別子である idx の両方が要る——freeze 前の run では `?` になる）。
- `メモ` は、その mark id に付いた決定ログの `note`（複数あれば最後のもの）。無ければ省略。
- 先頭の `[…]` はバケツ名（`要手修正` / `拒否×機械チェック未解決` / `未決`）。
  スコープを絞って読みたいときの目印で、並び順自体はページ→段→小節→パートを崩さない。

---

## 12. 音高の付け替え（repitch）

実装 `review/repitch.py`、テスト `tests/review/test_repitch.py`。
上位仕様 [review-tool.md](review-tool.md) §8「M1 の残課題」の
「音部記号・調号の修正は、五線上の位置を保ったまま音高を付け替える決定的な変換が必要」がこれ。

Audiveris が音部記号や調号を読み違えると、その小節の音符は **五線上の位置は正しいのに、
音名（`step` / `octave` / `alter`）が間違った音部記号・調号で解釈されたもの**になる
（例: Viola がト音記号に変わったのを見落とすと、アルト記号の C4 が B4 として出る = 6 度ずれる）。
フェーズ 1 で人が「この小節の音部記号は G2 ではなく C3」と承認したとき、各音符の五線上の
位置を保ったまま正しい音名を計算し直した小節を提案として出す。**AI に読ませる必要の無い
決定的な変換**で、フェーズ 2 に回る誤りをその分だけ減らせる。

### 12.1 API

```python
from review.repitch import reclef_cell
out = reclef_cell(score, 'P3', 11, {'clef': 'C3'}, [{'onset': '4', 'clef': 'G2'}])
out['content']    # CellContent（attributes / midAttributes / voices）
out['changed']    # bool。現状の CellContent と何か違えば真
out['warnings']   # [str, ...]
```

- `new_attributes` は CellContent の `attributes` と同じ形
  （`time` / `timeSymbol` / `key` / `clef`）。**キーを省くとその項目は現状のまま**
  （`{'clef': 'C3'}` なら拍子と調号は動かない）。`{'time': '3/4'}` のように `time` だけ
  渡すと `timeSymbol` は現状のまま残るので、記号を外したいときは明示的に `None` を渡す。
- `new_mid_attributes` は `[{'onset': '2', 'clef': 'G2'}, …]`。
  `None` なら現状の `midAttributes` を維持、`[]` なら全部削除。
- `score` は書き換えない純関数。返る `content` はすべて新しいオブジェクト。

補助の純関数（単体でテストできる）:

| 関数 | 意味 |
|---|---|
| `pitch_to_position(step, octave, clef)` | 音名 → **五線上の位置**（第 1 線 = 0、線と間で 1 ずつ。上が正） |
| `position_to_pitch(position, clef)` | その逆。`(step, octave)` |
| `parse_clef('G2(-1)')` | `('G', 2, -1)`。対応外は `RepitchError` |
| `key_alter_table(fifths)` / `key_alter_for(fifths, step)` | 調号 → 各音名の alter |
| `accidental_alter('natural')` | `<accidental>` の値 → alter。対応外は `None` |
| `diatonic_number` / `from_diatonic_number` | 全音階の通し番号（C4 = 28） |

### 12.2 五線上の位置

位置は「第 1 線 = 0、線と間で 1 ずつ増える整数」（第 n 線 = `2*(n-1)`、上が正）。
音部記号は「その記号が指す音がどの線に乗るか」で決まる:

| 記号 | 指す音 | 例 |
|---|---|---|
| `G` | **G4** が `<line>` の線 | `G2` の第 2 線 = G4、`G1` の第 1 線 = G4 |
| `F` | **F3** が `<line>` の線 | `F4` の第 4 線 = F3、`F3` の第 3 線 = F3 |
| `C` | **C4** が `<line>` の線 | `C3` の第 3 線 = C4、`C1` `C2` `C4` も同様 |

対応するのは `G` / `F` / `C` に線番号 1–5 が付いたもの（`G1` `G2` / `F3` `F4` `F5` /
`C1`–`C5`）と、そのオクターブ移高付き（`<clef-octave-change>`。CellContent の表記は
score.py に合わせて `G2(-1)`）。`percussion` `TAB` `none` や `<line>` の無い記号は
`RepitchError`——`reclef_cell` はその音符の音高を変えず warnings に書く。

**オクターブ移高の扱い**: MusicXML の `<pitch>` は移高後の実音なので、`G2(-1)` の第 2 線は
G3。`clef-octave-change` は「同じ位置が 7 全音階分ずれる」として位置の計算に入る。

### 12.3 変換の規則

1. **位置**は、現状の `(step, octave)` と「その音符の時点で有効だった**現状の**音部記号」
   （小節頭の有効 clef ＋ 現状の `midAttributes`）から求める。新しい音名は、同じ位置を
   「**新しい**音部記号」（`new_attributes.clef` ＋ `new_mid_attributes`）で読んだもの。
   `midAttributes` の区切りは **`index` があればそれ**（その `<attributes>` より前にある
   音符グループの数）、無ければ `onset`（§2.2 と同じ。`<backup>` の後ろに音部記号を置く
   出力があるので、`index` があるときはそちらが正しい）。
2. **alter の決め直し**（上から順に当てはめる）:
   1. XML に `<accidental>` を持つ音符は、**その記号が示す alter をそのまま使う**
      （印刷された記号は位置が変わっても同じ）。`cautionary` / `parentheses` も同じ扱い。
      微分音など alter に落ちない値は無視して次の規則に落ちる（warnings）。
   2. 前の小節から**タイで入ってくる音**（この小節に起点の無い tie stop）は、
      タイの起点と同じ alter を保つ → §12.4。
   3. 同じ小節内で**同じ位置に先行する明示の臨時記号**があればそれを引き継ぐ。
      声部はまたぐ（`accidental_plan` と同じ `(step, octave)` 単位）。
   4. どれも無ければ **新しい調号**（`new_attributes.key`。小節途中の `key` 変更も効く）が
      その音名に与える alter。
3. **音部記号も調号も実質変わらない**（音符ごとに見て有効な clef と key が現状と同じ）なら、
   `voices` はまったく触らない。拍子だけの変更や、小節末に置かれた「次の段の予告」の
   音部記号（`P3` idx 10 / 12、`P4` idx 12 が実例）はここに入る。
   `changed` は attributes / midAttributes / voices の差で決まるので、
   voices が不変でも attributes が変われば真。
4. **休符・音価・`onset`・タイの種類・連符・grace・声部・和音の構成は変えない**。
   和音は音ごとに変換する。`tie` は音名がキーなので**新しい音名に振り直す**（種類は不変）。
   `pitches` が `[]`（休符）や `"?"`（`<unpitched>`）の音符は触らない。

### 12.4 タイの整合

タイは同じ音を繋ぐので、前の小節から入ってくる音（この小節に起点の無い `stop` /
`stop+start`）は、タイの起点と同じ alter でなければならない。

- 前セルにタイの起点があり、**付け替えで位置が動かない**（音部記号が同じで調号だけ
  変わった場合など）なら、その音の alter は **現状のまま**にする
  （調号で決め直すと繋がらなくなるため）。その alter は以降の同じ位置にも引き継ぐ。
- 付け替えで **`(step, octave)` が動いた**なら、前セル（今回の変換対象ではない）の起点と
  必ず食い違う。このときは規則 2 のふつうの順序で alter を決め、**warnings に書く**。
  前のセルも同じ音部記号に直せば解消する。
- 前セルに起点が見つからない（片側だけのタイ）ときも warnings に書く。

`reclef_cell` は **1 セルだけ**を変換するので、隣のセルの面倒は見ない。
複数セルにまたがる音部記号の修正は、セルごとに `reclef_cell` を呼ぶ。

### 12.5 `bin/review_truth_marks.py --repitch`

```
python3 bin/review_truth_marks.py --xml … --truth … --out … [--idx 0-12] [--repitch]
```

`--repitch`（既定オフ。付けなければ従来どおり「attributes だけ差し替え・voices は現状のまま」）を
付けると、**音部記号・調号（小節途中のものを含む）に差があるセル**の提案を `reclef_cell` の
結果にする。実際に音高が変わったマークだけ:

- `reason` の末尾に `; 音高を五線位置を保って付け替え` が足される
- `evidence.repitch` が `true`（警告があれば `evidence.repitchWarnings`）

`source` は `"truth"` のまま。音高が変わらなかったセル（小節末の音部記号だけの差など）の
マークは `--repitch` なしとバイト単位で同じものになる。

### 12.6 既知の制約

1. **提案は必ず「作り直し」になる**（§6.2）。`midAttributes` が変われば作り直し、
   変わらなくても音高が総取り替えになるのでコスト判定が作り直しに倒れる。
   スラー・アーティキュレーション・連桁はそのまま失われる（`<print>` `<barline>`
   `<direction>` は引き継がれる）。§10-3 と同じ既知の制約。
2. 臨時記号の引き継ぎは **`(step, octave)` 単位**。小節の途中で音部記号が変わると、
   「同じ五線位置」と「同じ `(step, octave)`」が一致しなくなる。ここでは
   MusicXML の慣行（＝ `convert.accidental_plan` と同じ）に合わせて `(step, octave)` を採る。
   出力の `<accidental>` を付け直すのは `convert.accidental_plan` なので、この選び方だと
   付け替え結果と印刷される臨時記号が一致する。
3. **五線上の位置そのものを Audiveris が読み違えている音は直らない**。付け替えは
   「位置は正しい」という前提の変換で、直せるのは「位置は正しいが記号の解釈が違う」分だけ。
   残りはフェーズ 2（AI）の仕事。
4. `<transpose>`（移調楽器）と `<clef number>`（複数譜表）は見ない（§10-1 と同じ）。
5. 声部をまたぐ走査は `(onset, voice)` 順（`accidental_plan` と同じ）。
   `<backup>` で文書順と鳴る順が食い違う小節では、臨時記号の引き継ぎは**鳴る順**で決まる。
