#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/ai.py のテスト（プロンプト組み立て・claude -p 起動・キャッシュ・マーク合成）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

``claude`` の実呼び出しはしない。かわりに ``REVIEW_CLAUDE_BIN`` を、固定 JSON を返す
スタブ実行ファイル（このテストが一時ディレクトリに書く）に差し替える。
正常 / 説明文混じり / 壊れた出力→再試行 / タイムアウト を検証する。
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review import ai as ai_mod                                        # noqa: E402
from review import evtext                                              # noqa: E402

RUN_DIR_SRC = os.path.join(REPO, "runs", "korngold_quartet", "p1-4")
HAS_DATA = os.path.exists(os.path.join(RUN_DIR_SRC, "cells.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "manifest.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "crops", "ai"))
HAS_MAGICK = os.path.exists("/usr/local/bin/magick") or shutil.which("magick") is not None

SKIP_DATA = "テストデータがありません: %s" % RUN_DIR_SRC


STUB_SCRIPT = '''#!/usr/bin/env python3
import json, os, sys, time

DEFAULT_RESULT = json.dumps({
    "idx": 0,
    "parts": {
        "P1": {"verdict": "ok", "confidence": 0.9, "reason": "stub", "events": []},
        "P2": {"verdict": "ok", "confidence": 0.9, "reason": "stub", "events": []},
        "P3": {"verdict": "ok", "confidence": 0.9, "reason": "stub", "events": []},
        "P4": {"verdict": "ok", "confidence": 0.9, "reason": "stub", "events": []},
    },
})


def main():
    sys.stdin.read()
    mode = os.environ.get("REVIEW_CLAUDE_STUB_MODE", "good")
    cost = float(os.environ.get("REVIEW_CLAUDE_STUB_COST", "0.01"))

    sentinel = os.environ.get("REVIEW_CLAUDE_STUB_ENV_SENTINEL")
    if sentinel:
        with open(sentinel, "w") as f:
            f.write(os.environ.get("MAX_THINKING_TOKENS", ""))

    if mode == "timeout":
        time.sleep(float(os.environ.get("REVIEW_CLAUDE_STUB_SLEEP", "5")))
        return 0
    if mode == "exit-error":
        sys.stderr.write("stub: simulated claude failure\\n")
        return 1

    result_file = os.environ.get("REVIEW_CLAUDE_STUB_RESULT_FILE")
    if result_file:
        with open(result_file, "r", encoding="utf-8") as f:
            result_text = f.read()
    else:
        result_text = DEFAULT_RESULT

    if mode == "broken":
        text = "画像がうまく読めませんでした。"
    elif mode == "explain":
        text = "確認しました。以下が結果です。\\n\\n" + result_text + "\\n\\n以上です。"
    elif mode == "broken-then-good":
        counter_file = os.environ["REVIEW_CLAUDE_STUB_COUNTER_FILE"]
        n = 0
        if os.path.exists(counter_file):
            with open(counter_file) as f:
                n = int(f.read().strip() or "0")
        n += 1
        with open(counter_file, "w") as f:
            f.write(str(n))
        text = "not json {{{" if n == 1 else result_text
    else:
        text = result_text

    envelope = {
        "type": "result", "subtype": "success", "is_error": False,
        "result": text, "total_cost_usd": cost,
        "usage": {"input_tokens": 1234, "output_tokens": 321},
        "session_id": "stub-session", "duration_ms": 42,
    }
    sys.stdout.write(json.dumps(envelope))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def write_stub(tmp_dir):
    path = os.path.join(tmp_dir, "claude_stub.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(STUB_SCRIPT)
    st = os.stat(path)
    os.chmod(path, st.st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


def write_result_file(tmp_dir, name, obj):
    path = os.path.join(tmp_dir, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    return path


# --------------------------------------------------------------------------- extract_json

class ExtractJsonTest(unittest.TestCase):

    def test_plain(self):
        obj = ai_mod.extract_json_object('{"a": 1}')
        self.assertEqual(obj, {"a": 1})

    def test_prose_around(self):
        text = "考えてみます。\n\n{\"a\": 1, \"b\": [1,2,3]}\n\n以上です。"
        obj = ai_mod.extract_json_object(text)
        self.assertEqual(obj["a"], 1)

    def test_nested_braces_in_strings(self):
        text = 'noise { not json\n{"reason": "これは {括弧} を含む文です", "ok": true}'
        obj = ai_mod.extract_json_object(text)
        self.assertTrue(obj["ok"])

    def test_no_json_raises(self):
        with self.assertRaises(ValueError):
            ai_mod.extract_json_object("no json here at all")

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            ai_mod.extract_json_object("")


class ParseIdxSpecTest(unittest.TestCase):

    def test_range_and_list(self):
        self.assertEqual(ai_mod.parse_idx_spec("5-8,12"), [5, 6, 7, 8, 12])

    def test_valid_filter(self):
        self.assertEqual(ai_mod.parse_idx_spec("1-10", valid=[2, 4, 6]), [2, 4, 6])

    def test_empty(self):
        self.assertEqual(ai_mod.parse_idx_spec("", valid=[1, 2]), [1, 2])


# --------------------------------------------------------------------------- call_claude

class CallClaudeStubTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-ai-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = write_stub(self.tmp)

    def test_good_response(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        try:
            res = ai_mod.call_claude("hello", cwd=self.tmp, model="sonnet",
                                     claude_bin=self.stub, timeout=10)
        finally:
            os.environ.pop("REVIEW_CLAUDE_STUB_MODE", None)
        self.assertTrue(res["ok"])
        self.assertIsNotNone(res["text"])
        self.assertEqual(res["costUsd"], 0.01)
        self.assertIn("input_tokens", res["usage"])
        obj = ai_mod.extract_json_object(res["text"])
        self.assertEqual(obj["parts"]["P1"]["verdict"], "ok")

    def test_timeout(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "timeout"
        os.environ["REVIEW_CLAUDE_STUB_SLEEP"] = "3"
        try:
            res = ai_mod.call_claude("hello", cwd=self.tmp, model="sonnet",
                                     claude_bin=self.stub, timeout=0.3)
        finally:
            os.environ.pop("REVIEW_CLAUDE_STUB_MODE", None)
            os.environ.pop("REVIEW_CLAUDE_STUB_SLEEP", None)
        self.assertFalse(res["ok"])
        self.assertTrue(res["timedOut"])

    def test_exit_error(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "exit-error"
        try:
            res = ai_mod.call_claude("hello", cwd=self.tmp, model="sonnet",
                                     claude_bin=self.stub, timeout=10)
        finally:
            os.environ.pop("REVIEW_CLAUDE_STUB_MODE", None)
        self.assertFalse(res["ok"])
        self.assertIn("終了コード", res["error"])


# --------------------------------------------------------------------------- validate_*

class ValidateTest(unittest.TestCase):

    def _unit(self):
        content = {"attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": "G2"},
                  "midAttributes": [], "voices": {}}
        return {"idx": 0, "parts": {"P1": {"content": content, "hash": "x",
                                           "cropAi": "a.png", "cropGuides": None,
                                           "tieIn": []}}}

    def test_ok_without_events(self):
        voices, errs, warns = ai_mod.validate_ai_part(
            {"verdict": "ok", "events": []}, "4/4")
        self.assertEqual(voices, {})
        self.assertEqual(errs, [])

    def test_wrong_without_events_is_error(self):
        voices, errs, warns = ai_mod.validate_ai_part(
            {"verdict": "wrong", "events": []}, "4/4")
        self.assertTrue(errs)

    def test_wrong_with_bad_line(self):
        voices, errs, warns = ai_mod.validate_ai_part(
            {"verdict": "wrong", "events": ["bogus line"]}, "4/4")
        self.assertTrue(errs)

    def test_wrong_with_good_events(self):
        voices, errs, warns = ai_mod.validate_ai_part(
            {"verdict": "wrong", "events": ["v1 @0 C4 quarter", "v1 @1 D4 quarter",
                                            "v1 @2 E4 quarter", "v1 @3 F4 quarter"]},
            "4/4")
        self.assertEqual(errs, [])
        self.assertEqual(len(voices["1"]), 4)

    def test_validate_ai_result_missing_parts_field(self):
        out = ai_mod.validate_ai_result({"foo": "bar"}, self._unit())
        self.assertTrue(out["P1"][1])  # hard errors present

    def test_validate_ai_result_bad_verdict(self):
        out = ai_mod.validate_ai_result({"parts": {"P1": {"verdict": "maybe"}}}, self._unit())
        self.assertTrue(out["P1"][1])


# --------------------------------------------------------------------------- run_stack (real data + stub)

@unittest.skipUnless(HAS_DATA and HAS_MAGICK, SKIP_DATA)
class RunStackTest(unittest.TestCase):
    """runs/korngold_quartet/p1-4 を使うが、書き込みは一時コピーの run ディレクトリに
    対して行う（本番の phase2/marks.json には一切触れない）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-ai-run-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.run_dir = os.path.join(self.tmp, "run")
        shutil.copytree(RUN_DIR_SRC, self.run_dir)
        self.stub = write_stub(self.tmp)
        self._old_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def _ctx(self, tag, mode="verify", guides=False, limit_calls=None, jobs=1):
        return ai_mod.AiContext(self.run_dir, tag, mode=mode, model="sonnet",
                                guides=guides, claude_bin=self.stub, timeout=10,
                                limit_calls=limit_calls, jobs=jobs)

    def test_dry_run_lists_images_without_calling(self):
        ctx = self._ctx("dry")
        result = ai_mod.run(ctx, [7], dry_run=True)
        self.assertTrue(result["dryRun"])
        self.assertEqual(ctx.call_count, 0)
        self.assertIn("crops/ai/stack-0007.png", result["stacks"][0]["images"])

    def test_good_run_caches_on_second_call(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        ctx = self._ctx("good1")
        out1 = ai_mod.run(ctx, [7])
        self.assertEqual(out1["meta"]["runs"][-1]["cacheMisses"], 1)
        self.assertGreaterEqual(ctx.call_count, 1)
        first_calls = ctx.call_count

        ctx2 = self._ctx("good1")  # 同じ tag、同じ入力 -> 2 回目はキャッシュ
        out2 = ai_mod.run(ctx2, [7])
        self.assertEqual(out2["meta"]["runs"][-1]["cacheHits"], 1)
        self.assertEqual(ctx2.call_count, 0)
        self.assertEqual(first_calls, 1)  # verify モードは wrong 無しなら 1 呼び出し
        # meta.json は実行履歴の配列を tag 単位で積み上げる（2 回分残る）。
        self.assertEqual(len(out2["meta"]["runs"]), 2)

    def test_explanation_mixed_output_parses(self):
        result_path = write_result_file(self.tmp, "result-explain.json", {
            "idx": 5, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "explain"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        ctx = self._ctx("explain1")
        out = ai_mod.run(ctx, [5])
        self.assertEqual(ctx.call_count, 1)  # 説明文混じりでも 1 回で解析できる
        self.assertEqual(out["meta"]["markCount"], 0)

    def test_broken_then_good_triggers_one_retry(self):
        counter_path = os.path.join(self.tmp, "counter.txt")
        result_path = write_result_file(self.tmp, "result-btg.json", {
            "idx": 6, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "broken-then-good"
        os.environ["REVIEW_CLAUDE_STUB_COUNTER_FILE"] = counter_path
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        ctx = self._ctx("btg1")
        out = ai_mod.run(ctx, [6])
        self.assertEqual(ctx.call_count, 2)  # 1 回目 broken -> 2 回目で成功
        self.assertEqual(out["meta"]["markCount"], 0)

    def test_timeout_marks_unreadable_after_retry(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "timeout"
        os.environ["REVIEW_CLAUDE_STUB_SLEEP"] = "2"
        ctx = self._ctx("timeout1")
        ctx.timeout = 0.3
        out = ai_mod.run(ctx, [9])
        self.assertEqual(ctx.call_count, 2)  # 初回 + 再試行、どちらもタイムアウト
        marks = out["marks"]["marks"]
        self.assertEqual(len(marks), 4)  # 4 パートとも unreadable マーク
        for m in marks:
            self.assertEqual(m["category"], "other")
            self.assertIn("タイムアウト", m["reason"])

    def test_all_timeout_raw_is_not_cached(self):
        # 実運用で見つかった不具合の再現テスト: 全滅（呼び出し自体が一度も成功していない）
        # raw はキャッシュとして再利用してはいけない（タイムアウトを伸ばして再実行したのに
        # 古いタイムアウト結果が「キャッシュヒット」として返ってきては困る）。
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "timeout"
        os.environ["REVIEW_CLAUDE_STUB_SLEEP"] = "2"
        ctx = self._ctx("timeoutcache1")
        ctx.timeout = 0.3
        out1 = ai_mod.run(ctx, [4])
        self.assertEqual(ctx.call_count, 2)
        self.assertEqual(out1["meta"]["runs"][-1]["cacheMisses"], 1)

        # 同じ tag・同じ入力でもう一度（今度はタイムアウトしない設定で）実行すると、
        # 前回の全滅キャッシュを使い回さず、ちゃんと呼び直して成功結果が入る。
        result_path = write_result_file(self.tmp, "result-after-timeout.json", {
            "idx": 4, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        ctx2 = self._ctx("timeoutcache1")
        ctx2.timeout = 10
        out2 = ai_mod.run(ctx2, [4])
        self.assertEqual(out2["meta"]["runs"][-1]["cacheMisses"], 1)  # キャッシュヒットではない
        self.assertEqual(ctx2.call_count, 1)
        self.assertEqual(out2["meta"]["markCount"], 0)  # 全部 ok、unreadable マークは消えた

    def test_wrong_verdict_produces_diff_mark_with_correct_baseline(self):
        # P4:8 は既知のバグ（最後の和音が4分音符 -> 本当は8分）を検証データに使う。
        ctx = self._ctx("wrong1")
        sc = ctx.sc
        content = sc.cell_content("P4", 8)
        events = list(evtext.voices_to_lines(content["voices"]))
        # 最後の行 (@7/2 ...) の type を eighth に直す
        fixed_events = events[:-1] + [events[-1].replace("quarter", "eighth")]
        result_path = write_result_file(self.tmp, "result-wrong.json", {
            "idx": 8, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "wrong", "confidence": 0.8,
                       "reason": "最後の和音は8分音符に見える", "events": fixed_events},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = ai_mod.run(ctx, [8])
        marks = out["marks"]["marks"]
        p4_marks = [m for m in marks if m["scope"]["parts"] == ["P4"]]
        self.assertEqual(len(p4_marks), 1)
        m = p4_marks[0]
        self.assertEqual(m["category"], "duration")
        self.assertEqual(m["baseHash"]["P4:8"], sc.cell_hash("P4", 8))
        last_ev = m["proposal"]["measures"]["P4"][0]["voices"]["1"][-1]
        self.assertEqual(last_ev["dur"], "1/2")
        self.assertEqual(last_ev["type"], "eighth")
        # P1-P3 は ok (events なし) だったので、消えてしまってはいけない（バグの再発防止）
        for pid in ("P1", "P2", "P3"):
            self.assertFalse(any(m["scope"]["parts"] == [pid] for m in marks))

    def test_limit_calls_stops_run(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        ctx = self._ctx("limit1", limit_calls=1)
        with self.assertRaises(ai_mod.CallLimitExceeded):
            ai_mod.run(ctx, [3, 5])  # 2 スタック分呼ぼうとして 2 回目で超過

    def test_promote_merges_and_replaces(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        result_path = write_result_file(self.tmp, "result-p1.json", {
            "idx": 1, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P2": {"verdict": "ok", "confidence": 0.85, "reason": "画像通りで問題ない",
                       "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        ctx = self._ctx("promote1")
        ai_mod.run(ctx, [1])

        before = ai_mod._read_json(os.path.join(self.run_dir, "phase2", "marks.json"))
        before_ids = set(m["id"] for m in before["marks"])
        doc = ai_mod.promote(self.run_dir, "promote1")
        after_ids = set(m["id"] for m in doc["marks"])
        self.assertEqual(before_ids, after_ids)  # 全部 ok -> 新規マーク無し、既存は変えない
        # ただし P2:1 に rule マークがあれば aiDisagrees が付く
        rule_p2_1 = [m for m in doc["marks"]
                    if m["scope"]["parts"] == ["P2"] and m["scope"]["from"] == 1
                    and m["source"] == "rule"]
        for m in rule_p2_1:
            self.assertTrue(m.get("aiDisagrees"))

    def test_promote_missing_tag_raises(self):
        with self.assertRaises(ai_mod.AiError):
            ai_mod.promote(self.run_dir, "no-such-tag")

    def _wrong_result_for(self, ctx, idx, pid="P1"):
        """指定 idx/part の現状イベントを 1 音だけ書き換えた「wrong」レスポンスを作る
        （検収で見つかった不具合の再現に、実データの実際の attributes/時値へ合わせた
        妥当なイベント列が要るため）。"""
        content = ctx.sc.cell_content(pid, idx)
        lines = evtext.voices_to_lines(content["voices"])
        self.assertTrue(lines)
        tokens = lines[0].split()
        tokens[2] = "C4" if tokens[2] != "C4" else "D4"
        lines[0] = " ".join(tokens)
        parts = {}
        for p in ctx.part_ids:
            if p == pid:
                parts[p] = {"verdict": "wrong", "confidence": 0.7,
                           "reason": "test", "events": lines}
            else:
                parts[p] = {"verdict": "ok", "confidence": 0.9, "reason": "r",
                           "events": []}
        return {"idx": idx, "parts": parts}

    def test_split_runs_same_tag_do_not_overwrite_marks(self):
        # 検収で見つかった不具合の再現テスト: 同じ tag を --idx を分けて複数回実行しても、
        # marks.json / meta.json には全 idx 分のマークが残らなければいけない。
        ctx = self._ctx("split1")
        r1 = write_result_file(self.tmp, "split-idx1.json", self._wrong_result_for(ctx, 1))
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = r1
        out1 = ai_mod.run(ctx, [1])
        self.assertTrue(any(m["scope"]["from"] == 1 for m in out1["marks"]["marks"]))

        ctx2 = self._ctx("split1")  # 同じ tag、別の idx
        r2 = write_result_file(self.tmp, "split-idx2.json", self._wrong_result_for(ctx2, 2))
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = r2
        out2 = ai_mod.run(ctx2, [2])

        marks = out2["marks"]["marks"]
        idxs_with_marks = set(m["scope"]["from"] for m in marks)
        self.assertIn(1, idxs_with_marks, "1回目(idx=1)のマークが2回目の実行で消えている")
        self.assertIn(2, idxs_with_marks)

        # ディスクに書かれた marks.json も同様（CLI 経由で読む場合の確認）。
        on_disk = ai_mod._read_json(os.path.join(ctx.tag_dir, "marks.json"))
        idxs_on_disk = set(m["scope"]["from"] for m in on_disk["marks"])
        self.assertEqual(idxs_on_disk, idxs_with_marks)

        # meta.json は tag 全体の集計 + 実行履歴の配列になっている。
        meta = out2["meta"]
        self.assertEqual(sorted(meta["idxs"]), [1, 2])
        self.assertEqual(len(meta["runs"]), 2)
        self.assertEqual(meta["runs"][0]["idxs"], [1])
        self.assertEqual(meta["runs"][1]["idxs"], [2])
        self.assertEqual(meta["totalCalls"], meta["runs"][0]["totalCalls"]
                         + meta["runs"][1]["totalCalls"])

    def test_mixed_config_same_tag_raises_without_calling(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        ctx = self._ctx("mixed1", mode="verify")
        ai_mod.run(ctx, [1])

        ctx2 = self._ctx("mixed1", mode="transcribe")  # 同じ tag、違う mode
        with self.assertRaises(ai_mod.AiError):
            ai_mod.run(ctx2, [2])
        self.assertEqual(ctx2.call_count, 0)  # 呼び出しは一切していない

        ctx3 = self._ctx("mixed1", mode="verify", guides=True)  # guides だけ違う
        with self.assertRaises(ai_mod.AiError):
            ai_mod.run(ctx3, [2])
        self.assertEqual(ctx3.call_count, 0)

    def test_max_thinking_tokens_env_var_reaches_subprocess(self):
        sentinel = os.path.join(self.tmp, "mtt-sentinel.txt")
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_ENV_SENTINEL"] = sentinel
        ctx = self._ctx("mtt1")
        ctx.max_thinking_tokens = 4096
        ai_mod.run(ctx, [1])
        self.assertTrue(os.path.exists(sentinel))
        with open(sentinel) as f:
            self.assertEqual(f.read().strip(), "4096")

        raw = ai_mod._read_json(os.path.join(ctx.raw_dir, "stack-0001.json"))
        self.assertEqual(raw["maxThinkingTokens"], 4096)
        self.assertEqual(ctx.tag_dir and ai_mod._read_json(
            os.path.join(ctx.tag_dir, "meta.json"))["config"]["maxThinkingTokens"], 4096)

    def test_different_max_thinking_tokens_same_tag_raises(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        ctx = self._ctx("mtt2")
        ctx.max_thinking_tokens = 4096
        ai_mod.run(ctx, [1])

        ctx2 = self._ctx("mtt2")
        ctx2.max_thinking_tokens = 8192
        with self.assertRaises(ai_mod.AiError):
            ai_mod.run(ctx2, [2])
        self.assertEqual(ctx2.call_count, 0)

    def test_resynth_rebuilds_without_calling(self):
        ctx = self._ctx("resynth1")
        r1 = write_result_file(self.tmp, "resynth-idx1.json", self._wrong_result_for(ctx, 1))
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = r1
        ai_mod.run(ctx, [1])

        ctx2 = self._ctx("resynth1")
        r2 = write_result_file(self.tmp, "resynth-idx2.json", self._wrong_result_for(ctx2, 2))
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = r2
        ai_mod.run(ctx2, [2])

        before_calls = ctx.call_count + ctx2.call_count

        # marks.json をわざと壊しても、resynth で raw から復元できる。
        ai_mod._write_json_atomic(os.path.join(ctx.tag_dir, "marks.json"),
                                  {"version": 1, "phase": "notes", "marks": []})
        result = ai_mod.resynth(self.run_dir, "resynth1")
        idxs_with_marks = set(m["scope"]["from"] for m in result["marks"]["marks"])
        self.assertEqual(idxs_with_marks, {1, 2})
        # resynth 自体は呼び出しを一切しない（メタの callCount 総計は変わらない）。
        self.assertEqual(result["meta"]["totalCalls"], before_calls)

    def test_resynth_no_raw_raises(self):
        with self.assertRaises(ai_mod.AiError):
            ai_mod.resynth(self.run_dir, "empty-tag")

    # ---------------------------------------------------------------- バグ修正の回帰テスト

    def test_idx0_pickup_stack_is_not_skipped(self):
        # 検収で見つかった不具合の再現テスト: special="PICKUP"（弱起、idx 0）が
        # special="CAUTIONARY" と同じ扱いで skip されていた（build_stack_unit が
        # stack.get("special") の真偽だけを見ていたため）。PICKUP は本物の小節。
        ctx = self._ctx("idx0test")
        self.assertEqual(ctx.cells_doc["stacks"]["0"]["special"], "PICKUP")
        unit = ai_mod.build_stack_unit(ctx, 0)
        self.assertIsNotNone(unit)
        self.assertIn("P1", unit["parts"])

        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        out = ai_mod.run(ctx, [0])
        self.assertEqual(out["stacks"][0].get("skipped"), None)
        self.assertTrue(os.path.exists(os.path.join(ctx.raw_dir, "stack-0000.json")))
        self.assertIn(0, out["meta"]["idxs"])

    def test_transcribe_mode_creates_mark_from_diff_even_with_verdict_ok(self):
        # 検収で見つかった不具合の再現テスト: transcribe モードでは AI は現状の XML を
        # 見ておらず、verdict="ok" は「読み取れた」という意味でしかない。以前は
        # verify と同じロジックで「verdict=wrong のときだけ比較」していたため、
        # transcribe は常に 0 マークになっていた。
        ctx = self._ctx("transcribe-diff", mode="transcribe")
        content = ctx.sc.cell_content("P1", 3)
        lines = evtext.voices_to_lines(content["voices"])
        self.assertTrue(lines)
        tokens = lines[0].split()
        tokens[2] = "C4" if tokens[2] != "C4" else "D4"  # 1音目のピッチを変える
        lines[0] = " ".join(tokens)
        result_path = write_result_file(self.tmp, "transcribe-diff.json", {
            "idx": 3, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9,
                       "reason": "画像のとおり書き起こした", "events": lines},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = ai_mod.run(ctx, [3])
        marks = out["marks"]["marks"]
        p1_marks = [m for m in marks if m["scope"]["parts"] == ["P1"]]
        self.assertEqual(len(p1_marks), 1,
                         "transcribe で verdict=ok でも現状と食い違えばマークになるはず")
        self.assertEqual(p1_marks[0]["proposal"]["measures"]["P1"][0]
                         ["voices"]["1"][0]["pitches"], [tokens[2]])
        # P2-P4 は書き起こしが現状と一致（events=[] は「現状のまま」の意味）なのでマーク無し。
        for pid in ("P2", "P3", "P4"):
            self.assertFalse(any(m["scope"]["parts"] == [pid] for m in marks))

    def test_transcribe_mode_matching_events_creates_no_mark(self):
        # 逆方向の確認: 書き起こしが実際に現状と一致するなら、verdict=ok・events あり
        # でもマークは作られない（何でもかんでもマークになるわけではない）。
        ctx = self._ctx("transcribe-match", mode="transcribe")
        content = ctx.sc.cell_content("P1", 3)
        lines = evtext.voices_to_lines(content["voices"])
        result_path = write_result_file(self.tmp, "transcribe-match.json", {
            "idx": 3, "parts": {
                "P1": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": lines},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = ai_mod.run(ctx, [3])
        self.assertEqual(out["meta"]["markCount"], 0)

    # ---------------------------------------------------------------- --prompt-version

    def test_default_prompt_version_is_v2_and_includes_boundary_block(self):
        ctx = self._ctx("pv-default")
        self.assertEqual(ctx.prompt_version, ai_mod.DEFAULT_PROMPT_VERSION)
        unit = ai_mod.build_stack_unit(ctx, 7)
        prompt, prompt_version, _images = ai_mod.render_stack_prompt(
            unit, ctx.mode, ctx.part_names, prompt_version=ctx.prompt_version)
        self.assertEqual(prompt_version, "notes-verify-v2")
        self.assertIn("小節線をまたぐタイの判定", prompt)

    def test_prompt_version_v1_excludes_boundary_block(self):
        ctx = ai_mod.AiContext(self.run_dir, "pv-v1", mode="verify", model="sonnet",
                               claude_bin=self.stub, timeout=10, prompt_version="v1")
        unit = ai_mod.build_stack_unit(ctx, 7)
        prompt, prompt_version, _images = ai_mod.render_stack_prompt(
            unit, ctx.mode, ctx.part_names, prompt_version=ctx.prompt_version)
        self.assertEqual(prompt_version, "notes-verify-v1")
        self.assertNotIn("小節線をまたぐタイの判定", prompt)

    def test_mixed_prompt_version_same_tag_raises_without_calling(self):
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        ctx = ai_mod.AiContext(self.run_dir, "pv-mixed", mode="verify", model="sonnet",
                               claude_bin=self.stub, timeout=10, prompt_version="v2")
        ai_mod.run(ctx, [1])

        ctx2 = ai_mod.AiContext(self.run_dir, "pv-mixed", mode="verify", model="sonnet",
                                claude_bin=self.stub, timeout=10, prompt_version="v1")
        with self.assertRaises(ai_mod.AiError):
            ai_mod.run(ctx2, [2])
        self.assertEqual(ctx2.call_count, 0)

    # ---------------------------------------------------------------- 小節線をまたぐタイ

    def test_tie_pairing_creates_auto_mark_across_real_boundary(self):
        # P1 idx7 の最後の音と idx8 の最初の音は実データで同音高 (Eb5) かつ
        # どちらにも tie が付いていない（review_truth_check.py の「境界で同音高だが
        # タイが無い組」に実例がある）。idx7 側に AI が tie=start を付けたのに
        # idx8 側が変わらなければ、ツールが自動で idx8 側に tie=stop を補うはず。
        ctx = self._ctx("tiepair", mode="verify")
        c7 = ctx.sc.cell_content("P1", 7)
        lines7 = evtext.voices_to_lines(c7["voices"])
        self.assertEqual(lines7[-1], "v1 @11/4 Eb5 16th")
        wrong_lines = lines7[:-1] + [lines7[-1] + " tie=start"]
        result7 = write_result_file(self.tmp, "tiepair-idx7.json", {
            "idx": 7, "parts": {
                "P1": {"verdict": "wrong", "confidence": 0.8,
                       "reason": "小節末の弧が次小節へ続く", "events": wrong_lines},
                "P2": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P3": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
                "P4": {"verdict": "ok", "confidence": 0.9, "reason": "r", "events": []},
            }})
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result7
        ai_mod.run(ctx, [7])

        ctx2 = self._ctx("tiepair", mode="verify")  # 同じ tag、idx8 は「現状のまま」
        os.environ.pop("REVIEW_CLAUDE_STUB_RESULT_FILE", None)  # 既定の全 ok にする
        out = ai_mod.run(ctx2, [8])

        marks = out["marks"]["marks"]
        auto = [m for m in marks if m["scope"]["parts"] == ["P1"] and m["scope"]["from"] == 8]
        self.assertEqual(len(auto), 1, "idx8 側に自動対応付けのマークができているはず")
        m = auto[0]
        self.assertEqual(m["category"], "tie")
        self.assertEqual(m["source"], "ai")
        self.assertTrue(m["evidence"].get("autoTiePair"))
        first_ev = m["proposal"]["measures"]["P1"][0]["voices"]["1"][0]
        self.assertEqual(first_ev["pitches"], ["Eb5"])
        self.assertEqual(first_ev["tie"], {"Eb5": "stop"})

        # --no-tie-pairing 相当（resynth の tie_pairing=False）で作り直すと消える。
        result_no_pairing = ai_mod.resynth(self.run_dir, "tiepair", tie_pairing=False)
        marks2 = result_no_pairing["marks"]["marks"]
        self.assertFalse(any(m["scope"]["parts"] == ["P1"] and m["scope"]["from"] == 8
                             for m in marks2))
        # idx7 側の（本来の）マークは残っている。
        self.assertTrue(any(m["scope"]["parts"] == ["P1"] and m["scope"]["from"] == 7
                            for m in marks2))


class PairBoundaryTiesTest(unittest.TestCase):
    """``pair_boundary_ties`` の単体テスト（合成データ、ファイル不要）。"""

    @staticmethod
    def _content(pitches_events, clef="G2"):
        return {"attributes": {"time": "4/4", "timeSymbol": None, "key": 0, "clef": clef},
                "midAttributes": [], "voices": {"1": pitches_events}}

    @staticmethod
    def _ev(pitches, tie=None):
        e = {"onset": "0", "dur": "1", "type": "quarter", "dots": 0, "pitches": pitches}
        if tie:
            e["tie"] = tie
        return e

    @staticmethod
    def _unit(idx, parts_content):
        parts = {}
        for pid, content in parts_content.items():
            parts[pid] = {"content": content, "hash": "h-%s-%d" % (pid, idx),
                          "cropAi": None, "cropGuides": None, "tieIn": [],
                          "boundary": {"prevLast": None, "nextFirst": None}}
        return {"idx": idx, "stackImage": None, "contextImage": None, "parts": parts}

    def test_forward_direction_creates_new_mark_on_next_cell(self):
        content_a = self._content([self._ev(["C4"], tie={"C4": "start"})])
        content_b = self._content([self._ev(["C4"])])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b})}
        marks = []
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(len(touched), 1)
        self.assertEqual(len(marks), 1)
        m = marks[0]
        self.assertEqual(m["scope"], {"parts": ["P1"], "from": 6, "to": 6})
        self.assertEqual(m["category"], "tie")
        self.assertEqual(m["source"], "ai")
        self.assertTrue(m["evidence"]["autoTiePair"])
        self.assertEqual(m["confidence"], ai_mod.AUTO_TIE_DEFAULT_CONFIDENCE)
        self.assertEqual(m["proposal"]["measures"]["P1"][0]["voices"]["1"][0]["tie"],
                         {"C4": "stop"})

    def test_reverse_direction_creates_new_mark_on_previous_cell(self):
        content_a = self._content([self._ev(["D4"])])
        content_b = self._content([self._ev(["D4"], tie={"D4": "stop"})])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b})}
        marks = []
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(len(touched), 1)
        m = marks[0]
        self.assertEqual(m["scope"], {"parts": ["P1"], "from": 5, "to": 5})
        self.assertEqual(m["proposal"]["measures"]["P1"][0]["voices"]["1"][0]["tie"],
                         {"D4": "start"})

    def test_merges_into_existing_ai_mark(self):
        existing_content = self._content([self._ev(["E4"])])
        existing_mark = {
            "id": "p2-0006-P1-a1", "phase": "notes",
            "scope": {"parts": ["P1"], "from": 6, "to": 6},
            "baseHash": {"P1:6": "orig-hash"}, "source": "ai", "category": "pitch",
            "confidence": 0.77, "reason": "元の理由", "evidence": {},
            "proposal": {"measures": {"P1": [existing_content]}}, "supersedes": None,
        }
        content_a = self._content([self._ev(["E4"], tie={"E4": "start"})])
        content_b_base = self._content([self._ev(["E4"])])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b_base})}
        marks = [existing_mark]
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(touched, ["p2-0006-P1-a1"])
        self.assertEqual(len(marks), 1)  # 新規マークは作らず、既存を書き換える
        self.assertTrue(marks[0]["evidence"]["autoTiePair"])
        self.assertEqual(marks[0]["proposal"]["measures"]["P1"][0]["voices"]["1"][0]["tie"],
                         {"E4": "stop"})
        self.assertIn("自動で対にした", marks[0]["reason"])
        self.assertIn("元の理由", marks[0]["reason"])  # 元の reason は消さない

    def test_no_tie_on_either_side_is_left_alone(self):
        content_a = self._content([self._ev(["F4"])])
        content_b = self._content([self._ev(["F4"])])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b})}
        marks = []
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(touched, [])
        self.assertEqual(marks, [])

    def test_missing_next_unit_is_skipped_without_error(self):
        content_a = self._content([self._ev(["C4"], tie={"C4": "start"})])
        unit_by_idx = {5: self._unit(5, {"P1": content_a})}
        marks = []
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(touched, [])

    def test_multi_pitch_chord_patches_together(self):
        content_a = self._content([self._ev(["C4", "E4"],
                                             tie={"C4": "start", "E4": "start"})])
        content_b = self._content([self._ev(["C4", "E4"])])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b})}
        marks = []
        ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(len(marks), 1)
        tie = marks[0]["proposal"]["measures"]["P1"][0]["voices"]["1"][0]["tie"]
        self.assertEqual(tie, {"C4": "stop", "E4": "stop"})

    def test_already_consistent_ties_are_left_alone(self):
        content_a = self._content([self._ev(["C4"], tie={"C4": "start"})])
        content_b = self._content([self._ev(["C4"], tie={"C4": "stop"})])
        unit_by_idx = {5: self._unit(5, {"P1": content_a}),
                      6: self._unit(6, {"P1": content_b})}
        marks = []
        touched = ai_mod.pair_boundary_ties(marks, unit_by_idx, ai_mod.MarkIdAllocator())
        self.assertEqual(touched, [])
        self.assertEqual(marks, [])


if __name__ == "__main__":
    unittest.main()
