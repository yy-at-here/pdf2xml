#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/ai.py の repropose()（ヒント付き再提案、M3）のテスト。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

``claude`` の実呼び出しはしない。test_ai.py と同じ方式で、``REVIEW_CLAUDE_BIN`` を
固定 JSON を返すスタブ実行ファイルに差し替える。
"""

import copy
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(REPO, "bin"), REPO):  # bin/ = CLI modules, REPO = review/ package
    if _p not in sys.path:
        sys.path.insert(0, _p)

from review import ai as ai_mod                                       # noqa: E402
from review import evtext                                             # noqa: E402
from review.apply import load_marks                                   # noqa: E402
from review.score import Score                                        # noqa: E402

RUN_DIR_SRC = os.path.join(REPO, "runs", "korngold_quartet", "p1-4")
HAS_DATA = os.path.exists(os.path.join(RUN_DIR_SRC, "cells.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "manifest.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "crops", "ai"))
HAS_MAGICK = os.path.exists("/usr/local/bin/magick") or shutil.which("magick") is not None
SKIP_DATA = "テストデータがありません: %s" % RUN_DIR_SRC

# test_ai.py と同じスタブ（1個の JSON 封筒を返すだけ）。ここでは "good" 相当のみ使う。
STUB_SCRIPT = '''#!/usr/bin/env python3
import json, os, sys

def main():
    sys.stdin.read()
    cost = float(os.environ.get("REVIEW_CLAUDE_STUB_COST", "0.01"))
    result_file = os.environ.get("REVIEW_CLAUDE_STUB_RESULT_FILE")
    with open(result_file, "r", encoding="utf-8") as f:
        text = f.read()
    envelope = {
        "type": "result", "subtype": "success", "is_error": False,
        "result": text, "total_cost_usd": cost,
        "usage": {"input_tokens": 111, "output_tokens": 22},
        "session_id": "stub-session", "duration_ms": 10,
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


@unittest.skipUnless(HAS_DATA and HAS_MAGICK, SKIP_DATA)
class ReproposeTest(unittest.TestCase):
    """runs/korngold_quartet/p1-4 を使うが、書き込みは一時コピーの run
    ディレクトリに対して行う（本番の phase2/marks.json には一切触れない）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-repropose-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.run_dir = os.path.join(self.tmp, "run")
        shutil.copytree(RUN_DIR_SRC, self.run_dir)
        self.stub = write_stub(self.tmp)
        self.sc = Score.load(os.path.join(REPO, "output-run3-p1-4",
                                          "korngold_quartet.musicxml"))
        self._old_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def _marks_path(self):
        return os.path.join(self.run_dir, "phase2", "marks.json")

    def _decisions_path(self):
        return os.path.join(self.run_dir, "phase2", "decisions.jsonl")

    def _mark_by_id(self, mark_id):
        marks = load_marks(self._marks_path())
        for m in marks:
            if m["id"] == mark_id:
                return m
        return None

    def _repropose(self, mark_id, hint, **kwargs):
        kwargs.setdefault("model", "sonnet")
        kwargs.setdefault("claude_bin", self.stub)
        kwargs.setdefault("timeout", 10)
        return ai_mod.repropose(self.run_dir, mark_id, hint, **kwargs)

    # ------------------------------------------------------------ 正常系

    def test_hint_creates_new_mark_with_supersedes(self):
        # p2-0007-P3-r1 は本物の run にある rule マーク（proposal なし）。
        orig = self._mark_by_id("p2-0007-P3-r1")
        self.assertIsNotNone(orig)
        self.assertIsNone(orig["proposal"])

        content7 = self.sc.cell_content("P3", 7)
        lines = evtext.voices_to_lines(content7["voices"])
        self.assertTrue(lines)
        tokens = lines[-1].split()
        tokens[2] = "E4" if tokens[2] != "E4" else "F4"  # 最後の音を書き換える
        lines[-1] = " ".join(tokens)
        result_path = write_result_file(self.tmp, "repropose-good.json", {
            "idx": 7, "parts": {
                "P3": {"verdict": "wrong", "confidence": 0.88,
                       "reason": "ヒントどおり E ナチュラルだった", "events": lines},
            }})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path

        out = self._repropose("p2-0007-P3-r1", "3拍目の最後はEナチュラル")
        self.assertTrue(out["ok"])
        self.assertEqual(out["newMarkId"], "p2-0007-P3-h1")
        self.assertIn("durationMs", out)
        self.assertIn("costUsd", out)

        marks = load_marks(self._marks_path())
        ids = [m["id"] for m in marks]
        self.assertIn("p2-0007-P3-r1", ids)   # 元マークは消えない
        new_mark = self._mark_by_id("p2-0007-P3-h1")
        self.assertIsNotNone(new_mark)
        self.assertEqual(new_mark["source"], "hint")
        self.assertEqual(new_mark["supersedes"], "p2-0007-P3-r1")
        self.assertEqual(new_mark["scope"], {"parts": ["P3"], "from": 7, "to": 7})
        self.assertEqual(new_mark["baseHash"]["P3:7"], self.sc.cell_hash("P3", 7))
        self.assertEqual(new_mark["evidence"]["hint"], "3拍目の最後はEナチュラル")
        self.assertEqual(new_mark["evidence"]["model"], "sonnet")
        self.assertEqual(new_mark["evidence"]["originalMark"], "p2-0007-P3-r1")
        self.assertIn("promptVersion", new_mark["evidence"])
        self.assertEqual(new_mark["proposal"]["measures"]["P3"][0]["voices"]["1"][-1]
                         ["pitches"], [tokens[2]])

    def test_raw_output_is_saved(self):
        content7 = self.sc.cell_content("P3", 7)
        lines = evtext.voices_to_lines(content7["voices"])
        tokens = lines[-1].split()
        tokens[2] = "E4" if tokens[2] != "E4" else "F4"
        lines[-1] = " ".join(tokens)
        result_path = write_result_file(self.tmp, "repropose-raw.json", {
            "idx": 7, "parts": {
                "P3": {"verdict": "wrong", "confidence": 0.7, "reason": "r",
                       "events": lines}}})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        self._repropose("p2-0007-P3-r1", "ヒント文")

        raw_path = os.path.join(self.run_dir, "phase2", "ai-runs", "_repropose",
                                "raw", "p2-0007-P3-r1-1.json")
        self.assertTrue(os.path.exists(raw_path), raw_path)
        with open(raw_path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["markId"], "p2-0007-P3-r1")
        self.assertEqual(raw["idx"], 7)
        self.assertEqual(raw["part"], "P3")
        self.assertEqual(raw["hint"], "ヒント文")
        self.assertIn("prompt", raw)
        self.assertIn("images", raw)
        self.assertIn("final", raw)

        # 2 回目の呼び出しは n=2 のファイルになる（1回目を上書きしない）。
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        self._repropose("p2-0007-P3-r1", "別のヒント")
        raw_path2 = os.path.join(self.run_dir, "phase2", "ai-runs", "_repropose",
                                 "raw", "p2-0007-P3-r1-2.json")
        self.assertTrue(os.path.exists(raw_path2), raw_path2)

    # ------------------------------------------------------------ 差分なし

    def test_no_diff_returns_ok_without_new_mark(self):
        content7 = self.sc.cell_content("P3", 7)
        lines = evtext.voices_to_lines(content7["voices"])
        result_path = write_result_file(self.tmp, "repropose-nodiff.json", {
            "idx": 7, "parts": {
                "P3": {"verdict": "wrong", "confidence": 0.9,
                       "reason": "結局現状どおりだった", "events": lines}}})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path

        before_ids = set(m["id"] for m in load_marks(self._marks_path()))
        out = self._repropose("p2-0007-P3-r1", "3拍目を確認して")
        self.assertTrue(out["ok"])
        self.assertIsNone(out["newMarkId"])
        self.assertIn("差分なし", out["reason"])

        after_ids = set(m["id"] for m in load_marks(self._marks_path()))
        self.assertEqual(before_ids, after_ids)  # marks.json に何も追記されない

    def test_verdict_ok_without_events_is_also_no_diff(self):
        result_path = write_result_file(self.tmp, "repropose-ok.json", {
            "idx": 7, "parts": {
                "P3": {"verdict": "ok", "confidence": 0.9,
                       "reason": "現状で正しい"}}})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = self._repropose("p2-0007-P3-r1", "確認して")
        self.assertTrue(out["ok"])
        self.assertIsNone(out["newMarkId"])

    # ------------------------------------------------------------ エラー系

    def test_approved_original_mark_raises(self):
        with open(self._decisions_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": "2026-09-20T00:00:00Z",
                               "mark": "p2-0007-P3-r1", "action": "approve"}) + "\n")
        with self.assertRaises(ai_mod.AiError):
            self._repropose("p2-0007-P3-r1", "ヒント")

    def test_multi_part_scope_raises(self):
        marks = load_marks(self._marks_path())
        marks.append({
            "id": "p1-0007-stack-fake", "phase": "structure",
            "scope": {"parts": ["P1", "P2"], "from": 7, "to": 7},
            "baseHash": {}, "source": "rule", "category": "time-signature",
            "confidence": 0.5, "reason": "test", "evidence": {},
            "proposal": None, "supersedes": None,
        })
        with open(self._marks_path(), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "phase": "notes", "marks": marks}, f,
                      ensure_ascii=False)
        with self.assertRaises(ai_mod.AiError):
            self._repropose("p1-0007-stack-fake", "ヒント")

    def test_missing_mark_raises(self):
        with self.assertRaises(ai_mod.AiError):
            self._repropose("no-such-mark-id", "ヒント")

    def test_range_scope_raises(self):
        marks = load_marks(self._marks_path())
        marks.append({
            "id": "p2-0007-P3-range-fake", "phase": "notes",
            "scope": {"parts": ["P3"], "from": 7, "to": 8},
            "baseHash": {}, "source": "rule", "category": "other",
            "confidence": 0.5, "reason": "test", "evidence": {},
            "proposal": None, "supersedes": None,
        })
        with open(self._marks_path(), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "phase": "notes", "marks": marks}, f,
                      ensure_ascii=False)
        with self.assertRaises(ai_mod.AiError):
            self._repropose("p2-0007-P3-range-fake", "ヒント")

    # ------------------------------------------------------------ dry-run

    def test_dry_run_does_not_call_claude(self):
        # dry-run で使われるはずのないスタブ設定（結果ファイル未設定）でも、
        # 呼び出しをしないので落ちない。
        out = self._repropose("p2-0007-P3-r1", "ヒント", dry_run=True)
        self.assertTrue(out["dryRun"])
        self.assertEqual(out["idx"], 7)
        self.assertEqual(out["part"], "P3")
        self.assertIn("images", out)
        marks_after = load_marks(self._marks_path())
        self.assertFalse(any(m["id"] == "p2-0007-P3-h1" for m in marks_after))

    def test_dry_run_still_validates_scope_before_calling(self):
        with self.assertRaises(ai_mod.AiError):
            self._repropose("no-such-mark-id", "ヒント", dry_run=True)

    # ------------------------------------------------------------ marks.json の原子的な書き込み

    def test_marks_json_write_is_atomic(self):
        """``repropose`` が ``phase2/marks.json`` を書くのに使う ``_write_json_atomic`` は
        一時ファイル（``<path>.tmp``）に書いてから ``os.replace`` で置き換える。サーバ
        （reviewer/server/repropose.ts）は repropose を apply/preview/export とは別の
        キューに乗せるので、これらが並行に走りうる。apply 側は marks.json を読むだけ
        なので、書き込みが本当に「一時ファイル→置き換え」の形なら、読み手には常に
        「書き込み前の完全な内容」か「書き込み後の完全な内容」のどちらかしか見えず、
        壊れた（書きかけの）内容を読むことはないはず。これを ``os.replace`` を横取り
        して確認する: 置き換え **直前** まで宛先ファイルは前の内容のままで、置き換え元
        の一時ファイルは既に完全にパースできる JSON になっていることを検証する。"""
        marks_path = self._marks_path()
        with open(marks_path, encoding="utf-8") as f:
            before_text = f.read()
        json.loads(before_text)  # 前提: 今の marks.json 自体は壊れていない

        content7 = self.sc.cell_content("P3", 7)
        lines = evtext.voices_to_lines(content7["voices"])
        tokens = lines[-1].split()
        tokens[2] = "E4" if tokens[2] != "E4" else "F4"
        lines[-1] = " ".join(tokens)
        result_path = write_result_file(self.tmp, "repropose-atomic.json", {
            "idx": 7, "parts": {
                "P3": {"verdict": "wrong", "confidence": 0.8,
                       "reason": "atomic 書き込みの確認用", "events": lines}}})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path

        marks_path_abs = os.path.abspath(marks_path)
        replace_calls_for_marks = []
        real_replace = os.replace

        def spy_replace(src, dst):
            if os.path.abspath(dst) == marks_path_abs:
                # 置き換え「直前」: 宛先はまだ前の内容のまま（部分書き込みされていない）。
                with open(dst, encoding="utf-8") as f:
                    dst_before = f.read()
                self.assertEqual(dst_before, before_text)
                # 置き換え元（一時ファイル）は既に完全な JSON として書き終わっている。
                with open(src, encoding="utf-8") as f:
                    src_text = f.read()
                json.loads(src_text)
                self.assertTrue(src.endswith(".tmp"), src)
                replace_calls_for_marks.append(src)
            return real_replace(src, dst)

        with unittest.mock.patch("os.replace", side_effect=spy_replace):
            out = self._repropose("p2-0007-P3-r1", "atomic 書き込みの確認用ヒント")

        self.assertTrue(out["ok"])
        self.assertEqual(len(replace_calls_for_marks), 1,
                          "phase2/marks.json への os.replace が期待どおり 1 回呼ばれていません")
        self.assertFalse(os.path.exists(marks_path + ".tmp"),
                          "一時ファイルが rename 後も残っています")
        after_marks = load_marks(marks_path)
        self.assertTrue(any(m["id"] == out["newMarkId"] for m in after_marks))

    # ------------------------------------------------------------ タイの自動対応付け

    def test_tie_pairing_effect_on_repropose(self):
        # 実データ: P1 idx7 の最後の音と idx8 の最初の音はどちらも Eb5（タイなし）。
        c7 = self.sc.cell_content("P1", 7)
        c8 = self.sc.cell_content("P1", 8)
        lines7 = evtext.voices_to_lines(c7["voices"])
        lines8 = evtext.voices_to_lines(c8["voices"])
        self.assertEqual(lines7[-1].split()[2], "Eb5")
        self.assertEqual(lines8[0].split()[2], "Eb5")

        # 隣のセル (P1 idx7) に、タイを追加した既存の "ai" マークを用意する
        # （このマークが「隣のセルに既に存在する AI マーク」に相当する）。
        tied_content7 = copy.deepcopy(c7)
        last_ev = max(tied_content7["voices"]["1"],
                     key=lambda e: evtext.parse_frac(e["onset"]))
        last_ev.setdefault("tie", {})["Eb5"] = "start"
        marks = load_marks(self._marks_path())
        marks.append({
            "id": "p2-0007-P1-a1", "phase": "notes",
            "scope": {"parts": ["P1"], "from": 7, "to": 7},
            "baseHash": {"P1:7": self.sc.cell_hash("P1", 7)},
            "source": "ai", "category": "tie", "confidence": 0.8,
            "reason": "既存のタイ提案（テスト用）", "evidence": {},
            "proposal": {"measures": {"P1": [tied_content7]}}, "supersedes": None,
        })
        # 再提案の対象マーク: P1 idx8 の rule マーク（提案なし）
        marks.append({
            "id": "p2-0008-P1-r1", "phase": "notes",
            "scope": {"parts": ["P1"], "from": 8, "to": 8},
            "baseHash": {"P1:8": self.sc.cell_hash("P1", 8)},
            "source": "rule", "category": "other", "confidence": 0.4,
            "reason": "念のための確認マーク", "evidence": {}, "proposal": None,
            "supersedes": None,
        })
        with open(self._marks_path(), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "phase": "notes", "marks": marks}, f,
                      ensure_ascii=False)

        # ヒント再提案: idx8 の 2 番目の音のピッチを変える（先頭の音の tie には
        # 触れない。タイの対応付けは後処理が別途効くはず）。
        tokens = lines8[1].split()
        self.assertEqual(tokens[0], "v1")
        tokens[2] = "C#5" if tokens[2] != "C#5" else "D5"
        lines8[1] = " ".join(tokens)
        result_path = write_result_file(self.tmp, "repropose-tiepair.json", {
            "idx": 8, "parts": {
                "P1": {"verdict": "wrong", "confidence": 0.75,
                       "reason": "2番目の音の臨時記号が違う", "events": lines8}}})
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path

        out = self._repropose("p2-0008-P1-r1", "2拍目の臨時記号を確認して")
        self.assertTrue(out["ok"])
        self.assertIsNotNone(out["newMarkId"])

        new_mark = self._mark_by_id(out["newMarkId"])
        self.assertEqual(new_mark["source"], "hint")
        first_ev = new_mark["proposal"]["measures"]["P1"][0]["voices"]["1"][0]
        self.assertEqual(first_ev["pitches"], ["Eb5"])
        self.assertEqual(first_ev.get("tie"), {"Eb5": "stop"},
                         "隣の idx7 の既存 ai マークの tie=start と対にして "
                         "tie=stop が自動で補われるはず")

        # idx7 側の既存マークは変更されない（start 側は既にあるので触らない）。
        p1_7 = self._mark_by_id("p2-0007-P1-a1")
        last7 = p1_7["proposal"]["measures"]["P1"][0]["voices"]["1"][-1]
        self.assertEqual(last7["tie"], {"Eb5": "start"})


if __name__ == "__main__":
    unittest.main()
