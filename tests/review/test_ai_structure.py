#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/ai_structure.py のテスト（フェーズ1・構造レビューのプロンプト組み立て・

マーク合成・キャッシュ・resynth/promote・repitch の有無での提案の違い）。

実行: python3 -m unittest discover -s tests/review -p "test_*.py"

``claude`` の実呼び出しはしない。``tests/review/test_ai.py`` と同じスタブ実行ファイル
（``REVIEW_CLAUDE_BIN``）を使う。実データ ``runs/korngold_quartet/p1-4`` を一時コピーに
複製し、書き込みは一時コピー側だけに対して行う（本番の phase1/marks.json には一切触れない）。
"""

import copy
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

from review import ai_structure as struct_mod                          # noqa: E402
import review_ai_eval as eval_mod                                      # noqa: E402

RUN_DIR_SRC = os.path.join(REPO, "runs", "korngold_quartet", "p1-4")
HAS_DATA = os.path.exists(os.path.join(RUN_DIR_SRC, "cells.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "manifest.json")) and \
    os.path.exists(os.path.join(RUN_DIR_SRC, "crops", "ai"))
HAS_MAGICK = os.path.exists("/usr/local/bin/magick") or shutil.which("magick") is not None

SKIP_DATA = "テストデータがありません: %s" % RUN_DIR_SRC


STUB_SCRIPT = '''#!/usr/bin/env python3
import json, os, sys, time


def main():
    sys.stdin.read()
    mode = os.environ.get("REVIEW_CLAUDE_STUB_MODE", "good")
    cost = float(os.environ.get("REVIEW_CLAUDE_STUB_COST", "0.01"))

    if mode == "timeout":
        time.sleep(float(os.environ.get("REVIEW_CLAUDE_STUB_SLEEP", "5")))
        return 0
    if mode == "exit-error":
        sys.stderr.write("stub: simulated claude failure\\n")
        return 1

    result_file = os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"]
    with open(result_file, "r", encoding="utf-8") as f:
        result_text = f.read()

    if mode == "broken":
        text = "画像がうまく読めませんでした。"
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


# --------------------------------------------------------------------------- 応答の組み立て

def _record_ok(reason="画像どおり"):
    return {"verdict": "ok", "confidence": 0.9, "reason": reason}


def _record_wrong(attributes, mid_attributes=None, confidence=0.85, reason="画像と食い違う"):
    return {"verdict": "wrong", "confidence": confidence, "reason": reason,
           "attributes": attributes, "midAttributes": mid_attributes or []}


def default_response(ctx, unit):
    """unit の全 (part, idx) を verdict=ok にした、measureCount も一致する応答。"""
    parts = {}
    for pid in sorted(unit["parts"]):
        measures = {}
        for idx in unit["idxs"]:
            if idx in unit["parts"][pid]:
                measures[str(idx)] = _record_ok()
        parts[pid] = {"measures": measures}
    return {"measureCount": {"match": True, "observedCount": len(unit["idxs"]),
                             "confidence": 0.9, "reason": "縦線の数が一致"},
           "parts": parts}


def with_override(response, pid, idx, record):
    response = copy.deepcopy(response)
    response["parts"][pid]["measures"][str(idx)] = record
    return response


# --------------------------------------------------------------------------- 基本ユニットテスト（実データ不要）

class ParseSystemsSpecTest(unittest.TestCase):

    def test_simple_list(self):
        self.assertEqual(struct_mod.parse_systems_spec("1:2,1:3"), [(1, 2), (1, 3)])

    def test_range(self):
        self.assertEqual(struct_mod.parse_systems_spec("1:2-4"), [(1, 2), (1, 3), (1, 4)])

    def test_empty(self):
        self.assertEqual(struct_mod.parse_systems_spec(""), [])


class SystemsForIdxsTest(unittest.TestCase):

    def test_maps_idxs_to_systems(self):
        manifest = {"systems": [
            {"sheet": 1, "system": 1, "idxFrom": 0, "idxTo": 4},
            {"sheet": 1, "system": 2, "idxFrom": 5, "idxTo": 8},
        ]}
        self.assertEqual(struct_mod.systems_for_idxs(manifest, [2, 7]), [(1, 1), (1, 2)])
        self.assertEqual(struct_mod.systems_for_idxs(manifest, [3]), [(1, 1)])


class ValidateStructureResultTest(unittest.TestCase):

    def _unit(self):
        return {"idxs": [0, 1],
               "parts": {"P1": {0: {"attributes": {}, "midAttributes": [], "hash": "h"},
                                1: {"attributes": {}, "midAttributes": [], "hash": "h"}}}}

    def test_valid_ok(self):
        obj = {"measureCount": {"match": True}, "parts": {
            "P1": {"measures": {"0": _record_ok(), "1": _record_ok()}}}}
        mc, records, errors = struct_mod.validate_structure_result(obj, self._unit())
        self.assertEqual(errors, [])
        self.assertEqual(records[("P1", 0)]["verdict"], "ok")

    def test_missing_parts_is_error(self):
        mc, records, errors = struct_mod.validate_structure_result({"measureCount": {}}, self._unit())
        self.assertTrue(errors)

    def test_wrong_without_attributes_is_error(self):
        obj = {"measureCount": {"match": True}, "parts": {
            "P1": {"measures": {"0": {"verdict": "wrong", "confidence": 0.5, "reason": "x"},
                                "1": _record_ok()}}}}
        mc, records, errors = struct_mod.validate_structure_result(obj, self._unit())
        self.assertTrue(errors)

    def test_not_a_dict(self):
        mc, records, errors = struct_mod.validate_structure_result("not json", self._unit())
        self.assertTrue(errors)


# --------------------------------------------------------------------------- 実データを使うテスト

@unittest.skipUnless(HAS_DATA and HAS_MAGICK, SKIP_DATA)
class RunSystemTest(unittest.TestCase):
    """runs/korngold_quartet/p1-4 の一時コピーに対して実行する
    （本番の phase1/marks.json・phase1/ai-runs/ には一切触れない）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-ai-structure-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.run_dir = os.path.join(self.tmp, "run")
        shutil.copytree(RUN_DIR_SRC, self.run_dir)
        self.stub = write_stub(self.tmp)
        self._old_env = dict(os.environ)
        self._old_have_repitch = struct_mod.HAVE_REPITCH
        self._old_reclef_cell = struct_mod.reclef_cell
        self.addCleanup(self._restore_repitch)

    def _restore_repitch(self):
        struct_mod.HAVE_REPITCH = self._old_have_repitch
        struct_mod.reclef_cell = self._old_reclef_cell

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def _ctx(self, tag, limit_calls=None, jobs=1, prompt_version=None):
        return struct_mod.StructureAiContext(
            self.run_dir, tag, model="sonnet", claude_bin=self.stub, timeout=10,
            limit_calls=limit_calls, jobs=jobs, prompt_version=prompt_version)

    def _unit(self, ctx, sheet, system):
        unit = struct_mod.build_system_unit(ctx, sheet, system)
        self.assertIsNotNone(unit)
        return unit

    # -- dry-run / 基本 ------------------------------------------------------

    def test_dry_run_lists_images_without_calling(self):
        ctx = self._ctx("dry")
        result = struct_mod.run(ctx, [(1, 2)], dry_run=True)
        self.assertTrue(result["dryRun"])
        self.assertEqual(ctx.call_count, 0)
        images = result["systems"][0]["images"]
        # 段全体の画像は幅が 2400px を超えると縮小コピーのパスになる（そのままの
        # 場合もある）。小節ごとのスタック画像は縮小しない。
        self.assertTrue(any(p.endswith("system-1-2.png") for p in images))
        self.assertIn("crops/ai/stack-0007.png", images)

    def test_good_run_caches_on_second_call(self):
        ctx = self._ctx("good1")
        unit = self._unit(ctx, 1, 2)
        result_path = write_result_file(self.tmp, "good1.json", default_response(ctx, unit))
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out1 = struct_mod.run(ctx, [(1, 2)])
        self.assertEqual(out1["meta"]["runs"][-1]["cacheMisses"], 1)
        self.assertGreaterEqual(ctx.call_count, 1)

        ctx2 = self._ctx("good1")
        out2 = struct_mod.run(ctx2, [(1, 2)])
        self.assertEqual(out2["meta"]["runs"][-1]["cacheHits"], 1)
        self.assertEqual(ctx2.call_count, 0)
        self.assertEqual(len(out2["meta"]["runs"]), 2)

    def test_mark_id_scheme(self):
        # idx7 は全パート同じ拍子変更 -> スタックマーク "p1-0007-ALL-a1"。
        ctx = self._ctx("idscheme")
        unit = self._unit(ctx, 1, 2)
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "3/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs))
        result_path = write_result_file(self.tmp, "idscheme.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 2)])
        marks = out["marks"]["marks"]
        stack_marks = [m for m in marks if m["scope"]["from"] == 7]
        self.assertEqual(len(stack_marks), 1)
        self.assertEqual(stack_marks[0]["id"], "p1-0007-ALL-a1")
        self.assertEqual(sorted(stack_marks[0]["scope"]["parts"]), ["P1", "P2", "P3", "P4"])

    # -- 拍子のスタックマーク・rule との統合 ----------------------------------

    def test_time_signature_stack_mark_agrees_with_rule(self):
        # idx7 は本番の phase1/marks.json に既に rule マーク(p1-0007-ALL-r1)があり、
        # P1/P2/P4 が同じ量(1拍)だけ不足していると指摘している。AI が 3/4 を提案し、
        # その合計拍(3)が実際に埋まっている拍数(3)と一致する -> source=ai+rule、確信度アップ。
        ctx = self._ctx("timeagree")
        unit = self._unit(ctx, 1, 2)
        self.assertTrue(unit["ruleMarks"], "実データの idx7 に rule マークがあるはず")
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "3/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs, reason="段に3/4が印刷されている"))
        result_path = write_result_file(self.tmp, "timeagree.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 2)])
        marks = out["marks"]["marks"]
        m = next(mk for mk in marks if mk["scope"]["from"] == 7)
        self.assertEqual(m["source"], "ai+rule")
        self.assertEqual(m["category"], "time-signature")
        self.assertIn("absorbedRuleMarks", m["evidence"])
        self.assertEqual(m["evidence"]["absorbedRuleMarks"], ["p1-0007-ALL-r1"])
        self.assertGreater(m["confidence"], 0.85)  # 一致でブースト
        for pid in ("P1", "P2", "P3", "P4"):
            content = m["proposal"]["measures"][pid][0]
            self.assertEqual(content["attributes"]["time"], "3/4")
            self.assertIsNone(content["attributes"]["timeSymbol"])
            # key/clef は変えていない
            self.assertEqual(content["attributes"]["key"], ctx.sc.cell_content(pid, 7)["attributes"]["key"])
            self.assertEqual(content["attributes"]["clef"], ctx.sc.cell_content(pid, 7)["attributes"]["clef"])
            # voices は変えていない（提案は attributes.time/timeSymbol だけ差し替え）
            self.assertEqual(content["voices"], ctx.sc.cell_content(pid, 7)["voices"])

    def test_time_signature_stack_mark_disagrees_with_rule(self):
        # 5/4 は実際の拍数(3または4)と一致しない -> rule はあるが数値が食い違う
        # -> source=ai+rule のまま、確信度は下げる。
        ctx = self._ctx("timedisagree")
        unit = self._unit(ctx, 1, 2)
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "5/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs, confidence=0.7))
        result_path = write_result_file(self.tmp, "timedisagree.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 2)])
        m = next(mk for mk in out["marks"]["marks"] if mk["scope"]["from"] == 7)
        self.assertEqual(m["source"], "ai+rule")
        self.assertLess(m["confidence"], 0.7)  # 不一致で確信度が下がる
        self.assertIn("要確認", m["reason"])

    def test_ai_ok_despite_rule_creates_disagreement(self):
        # AI が idx7 を全パート ok と判定 -> rule マークは残り、aiDisagrees が付く（promote 経由）。
        ctx = self._ctx("aiok")
        unit = self._unit(ctx, 1, 2)
        resp = default_response(ctx, unit)  # 全部 ok のまま
        result_path = write_result_file(self.tmp, "aiok.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 2)])
        doc = struct_mod.promote(self.run_dir, "aiok")
        rule_mark = next(m for m in doc["marks"] if m["id"] == "p1-0007-ALL-r1")
        self.assertTrue(rule_mark.get("aiDisagrees"))
        self.assertTrue(rule_mark.get("aiDisagreements"))

    # -- 音部記号/調号のセルマーク・repitch の有無 -----------------------------

    def test_clef_mark_fallback_without_repitch(self):
        struct_mod.HAVE_REPITCH = False
        ctx = self._ctx("cleffallback")
        unit = self._unit(ctx, 1, 3)  # idx 9-12、P3:11 を含む
        resp = default_response(ctx, unit)
        current = ctx.sc.cell_content("P3", 11)
        new_attrs = dict(current["attributes"])
        new_attrs["clef"] = "C3"
        new_mid = [{"onset": "4", "clef": "G2"}]
        resp = with_override(resp, "P3", 11, _record_wrong(new_attrs, new_mid))
        result_path = write_result_file(self.tmp, "cleffallback.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 3)])
        marks = out["marks"]["marks"]
        m = next(mk for mk in marks if mk["scope"]["parts"] == ["P3"] and mk["scope"]["from"] == 11)
        self.assertEqual(m["category"], "clef")
        self.assertFalse(m["evidence"]["repitch"])
        self.assertIn("repitch", m["reason"].lower() + m["reason"])  # 日本語の注記が入っている
        content = m["proposal"]["measures"]["P3"][0]
        self.assertEqual(content["attributes"]["clef"], "C3")
        self.assertEqual(content["midAttributes"], new_mid)
        # フォールバックは voices を一切変えない
        self.assertEqual(content["voices"], current["voices"])

    def test_clef_mark_uses_repitch_when_available(self):
        fake_content = {"attributes": {"time": "4/4", "timeSymbol": "common", "key": -3,
                                       "clef": "C3"},
                        "midAttributes": [{"onset": "4", "clef": "G2"}],
                        "voices": {"1": [{"onset": "0", "dur": "4", "type": "whole", "dots": 0,
                                          "pitches": ["E5"]}]}}
        calls = []

        def fake_reclef_cell(score, part_id, idx, new_attributes, new_mid_attributes=None):
            calls.append((part_id, idx, dict(new_attributes), list(new_mid_attributes or [])))
            return {"content": copy.deepcopy(fake_content), "changed": True, "warnings": []}

        struct_mod.HAVE_REPITCH = True
        struct_mod.reclef_cell = fake_reclef_cell

        ctx = self._ctx("cleprepitch")
        unit = self._unit(ctx, 1, 3)
        resp = default_response(ctx, unit)
        current = ctx.sc.cell_content("P3", 11)
        new_attrs = dict(current["attributes"])
        new_attrs["clef"] = "C3"
        new_mid = [{"onset": "4", "clef": "G2"}]
        resp = with_override(resp, "P3", 11, _record_wrong(new_attrs, new_mid))
        result_path = write_result_file(self.tmp, "cleprepitch.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 3)])
        marks = out["marks"]["marks"]
        m = next(mk for mk in marks if mk["scope"]["parts"] == ["P3"] and mk["scope"]["from"] == 11)
        self.assertTrue(m["evidence"]["repitch"])
        content = m["proposal"]["measures"]["P3"][0]
        self.assertEqual(content, fake_content)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "P3")
        self.assertEqual(calls[0][1], 11)

    def test_ghost_mid_attributes_removal_p4_idx12(self):
        # P4:12 は現状に幽霊の midAttributes（clef F3）がある。AI が「無い」と読めば
        # midAttributes を空にする提案ができる（フォールバック、repitch 無し）。
        struct_mod.HAVE_REPITCH = False
        ctx = self._ctx("ghostmid")
        current = ctx.sc.cell_content("P4", 12)
        self.assertTrue(current["midAttributes"], "実データに幽霊 midAttributes があるはず")
        unit = self._unit(ctx, 1, 3)
        resp = default_response(ctx, unit)
        new_attrs = dict(current["attributes"])
        resp = with_override(resp, "P4", 12, _record_wrong(new_attrs, []))
        result_path = write_result_file(self.tmp, "ghostmid.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 3)])
        m = next(mk for mk in out["marks"]["marks"]
                if mk["scope"]["parts"] == ["P4"] and mk["scope"]["from"] == 12)
        self.assertEqual(m["proposal"]["measures"]["P4"][0]["midAttributes"], [])

    # -- 小節数不一致 ---------------------------------------------------------

    def test_measure_count_mismatch_creates_no_proposal_mark(self):
        ctx = self._ctx("mcount")
        unit = self._unit(ctx, 1, 1)  # idx 0-4, 5小節
        resp = default_response(ctx, unit)
        resp["measureCount"] = {"match": False, "observedCount": 6, "confidence": 0.6,
                                "reason": "6本目の縦線がidx2とidx3の間にある疑い"}
        result_path = write_result_file(self.tmp, "mcount.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 1)])
        marks = out["marks"]["marks"]
        m = next(mk for mk in marks if mk["scope"]["from"] == 0 and mk["scope"]["to"] == 4)
        self.assertEqual(m["category"], "measure-split")  # observed(6) > xml(5)
        self.assertIsNone(m["proposal"])
        self.assertEqual(sorted(m["scope"]["parts"]), ["P1", "P2", "P3", "P4"])

    def test_measure_count_match_creates_no_mark(self):
        ctx = self._ctx("mcountok")
        unit = self._unit(ctx, 1, 1)
        resp = default_response(ctx, unit)
        result_path = write_result_file(self.tmp, "mcountok.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 1)])
        self.assertEqual(out["meta"]["markCount"], 0)

    # -- unreadable / 再試行 / 呼び出し制限 -----------------------------------

    def test_unreadable_creates_mark(self):
        ctx = self._ctx("unreadable1")
        unit = self._unit(ctx, 1, 1)
        resp = default_response(ctx, unit)
        resp = with_override(resp, "P1", 2, {"verdict": "unreadable", "confidence": 0.0,
                                             "reason": "インクが薄く読めない"})
        result_path = write_result_file(self.tmp, "unreadable1.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 1)])
        m = next(mk for mk in out["marks"]["marks"]
                if mk["scope"]["parts"] == ["P1"] and mk["scope"]["from"] == 2)
        self.assertEqual(m["category"], "other")
        self.assertIsNone(m["proposal"])

    def test_broken_then_good_triggers_one_retry(self):
        ctx = self._ctx("btg1")
        unit = self._unit(ctx, 1, 1)
        counter_path = os.path.join(self.tmp, "btg-counter.txt")
        result_path = write_result_file(self.tmp, "btg1.json", default_response(ctx, unit))
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "broken-then-good"
        os.environ["REVIEW_CLAUDE_STUB_COUNTER_FILE"] = counter_path
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        out = struct_mod.run(ctx, [(1, 1)])
        self.assertEqual(ctx.call_count, 2)
        self.assertEqual(out["meta"]["markCount"], 0)

    def test_limit_calls_stops_run(self):
        ctx = self._ctx("limit1", limit_calls=1)
        with self.assertRaises(struct_mod.CallLimitExceeded):
            struct_mod.run(ctx, [(1, 1), (1, 2)])

    def test_mixed_config_same_tag_raises_without_calling(self):
        ctx = self._ctx("mixedcfg")
        unit = self._unit(ctx, 1, 1)
        result_path = write_result_file(self.tmp, "mixedcfg.json", default_response(ctx, unit))
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 1)])

        ctx2 = struct_mod.StructureAiContext(self.run_dir, "mixedcfg", model="opus",
                                             claude_bin=self.stub, timeout=10)
        with self.assertRaises(struct_mod.AiError):
            struct_mod.run(ctx2, [(1, 2)])
        self.assertEqual(ctx2.call_count, 0)

    # -- resynth / promote ----------------------------------------------------

    def test_resynth_rebuilds_without_calling(self):
        ctx = self._ctx("resynth1")
        unit = self._unit(ctx, 1, 2)
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "3/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs))
        result_path = write_result_file(self.tmp, "resynth1.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 2)])
        before_calls = ctx.call_count

        struct_mod._write_json_atomic(os.path.join(ctx.tag_dir, "marks.json"),
                                      {"version": 1, "phase": "structure", "marks": []})
        result = struct_mod.resynth(self.run_dir, "resynth1")
        self.assertTrue(any(m["scope"]["from"] == 7 for m in result["marks"]["marks"]))
        self.assertEqual(result["meta"]["totalCalls"], before_calls)

    def test_resynth_no_raw_raises(self):
        with self.assertRaises(struct_mod.AiError):
            struct_mod.resynth(self.run_dir, "no-such-tag")

    def test_promote_merges_and_replaces(self):
        ctx = self._ctx("promote1")
        unit = self._unit(ctx, 1, 2)
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "3/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs))
        result_path = write_result_file(self.tmp, "promote1.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 2)])

        with open(os.path.join(self.run_dir, "phase1", "marks.json"), "r", encoding="utf-8") as f:
            before = json.load(f)
        before_ids = set(m["id"] for m in before["marks"])
        self.assertIn("p1-0007-ALL-r1", before_ids)

        doc = struct_mod.promote(self.run_dir, "promote1")
        after_ids = set(m["id"] for m in doc["marks"])
        # 統合されたので rule マーク単独は消え、新しい ai+rule マークに置き換わる
        self.assertNotIn("p1-0007-ALL-r1", after_ids)
        self.assertIn("p1-0007-ALL-a1", after_ids)
        # 他の rule マークはそのまま残る
        self.assertIn("p1-0014-ALL-r1", after_ids)

    def test_promote_missing_tag_raises(self):
        with self.assertRaises(struct_mod.AiError):
            struct_mod.promote(self.run_dir, "no-such-tag")


# --------------------------------------------------------------------------- eval (phase 1)

@unittest.skipUnless(HAS_DATA and HAS_MAGICK, SKIP_DATA)
class EvalPhase1Test(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-ai-structure-eval-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.run_dir = os.path.join(self.tmp, "run")
        shutil.copytree(RUN_DIR_SRC, self.run_dir)
        self.stub = write_stub(self.tmp)
        self._old_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def test_detects_and_matches_known_time_signature_error(self):
        ctx = struct_mod.StructureAiContext(self.run_dir, "eval1", model="sonnet",
                                            claude_bin=self.stub, timeout=10)
        unit = struct_mod.build_system_unit(ctx, 1, 2)
        resp = default_response(ctx, unit)
        for pid in ("P1", "P2", "P3", "P4"):
            attrs = dict(ctx.sc.cell_content(pid, 7)["attributes"])
            attrs["time"] = "3/4"
            attrs["timeSymbol"] = None
            resp = with_override(resp, pid, 7, _record_wrong(attrs))
        result_path = write_result_file(self.tmp, "eval1.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 2)])

        truth_cells = {}
        for pid in ("P1", "P2", "P3", "P4"):
            truth_cells["%s:7" % pid] = {
                "attributes": {"time": "3/4", "timeSymbol": None,
                              "key": ctx.sc.cell_content(pid, 7)["attributes"]["key"],
                              "clef": ctx.sc.cell_content(pid, 7)["attributes"]["clef"]},
                "certainty": "high",
            }
        truth_path = write_result_file(self.tmp, "truth.json", {"cells": truth_cells})
        report = eval_mod.build_report(self.run_dir, "eval1", truth_path, phase=1)
        self.assertEqual(report["summary"]["wrongCells"], 4)
        self.assertEqual(report["summary"]["detectionRecall"], 1.0)
        self.assertEqual(report["summary"]["exactMatchRate"], 1.0)
        # truth に「正しいセル」が無いので falseMarkRate は定義されない(分母0)。
        self.assertIsNone(report["summary"]["falseMarkRate"])

    def test_false_mark_counted_when_correct_cell_gets_marked(self):
        ctx = struct_mod.StructureAiContext(self.run_dir, "eval2", model="sonnet",
                                            claude_bin=self.stub, timeout=10)
        unit = struct_mod.build_system_unit(ctx, 1, 1)
        resp = default_response(ctx, unit)
        # idx1 は正しいのに AI が clef 変更を誤検出したケース
        current = ctx.sc.cell_content("P3", 1)
        attrs = dict(current["attributes"])
        attrs["clef"] = "G2"
        resp = with_override(resp, "P3", 1, _record_wrong(attrs))
        result_path = write_result_file(self.tmp, "eval2.json", resp)
        os.environ["REVIEW_CLAUDE_STUB_MODE"] = "good"
        os.environ["REVIEW_CLAUDE_STUB_RESULT_FILE"] = result_path
        struct_mod.run(ctx, [(1, 1)])

        truth_cells = {"P3:1": {"attributes": current["attributes"], "certainty": "high"}}
        truth_path = write_result_file(self.tmp, "truth2.json", {"cells": truth_cells})
        report = eval_mod.build_report(self.run_dir, "eval2", truth_path, phase=1)
        self.assertEqual(report["summary"]["correctCells"], 1)
        self.assertEqual(report["summary"]["falseMarkRate"], 1.0)


if __name__ == "__main__":
    unittest.main()
