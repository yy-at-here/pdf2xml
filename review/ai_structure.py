#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/ai_structure.py -- AI 校正レビュー（フェーズ 1・構造）の実行ハーネス。

Python 3.8 / stdlib のみ。フェーズ 2（``review/ai.py``）の仕組み（``claude -p`` の
起動・キャッシュ・検証と再試行・tag ごとの ``ai-runs/``）を流用する。**このモジュールは
``review.ai`` の部品を import して使うだけで、``review.ai`` 自体は変更しない**
（``docs/specs/review-tool.md`` §6・§8「M1 の残課題」、``docs/specs/review-ai.md``）。

フェーズ 2 との違い:

* **ユニット = 段（system）**。1 idx（小節）ではなく、``manifest['systems']`` の 1 段
  （4パート × 段内の全小節）が 1 回の ``claude -p`` 呼び出しの単位。
* 画像は「段全体」＋「小節ごとのスタック切り抜き」（``crops/ai/stack-XXXX.png``）だけ。
  フェーズ 2 のようなパートごとの拡大画像は使わない（構造記号は音符ほど密でないため）。
* AI の出力は「小節ごと・パートごとの有効な attributes/midAttributes」＋「段の小節数の
  一致確認」。マーク化は拍子（スタックマーク優先）・音部記号/調号（パート別セルマーク、
  ``review.repitch.reclef_cell`` があれば音高を再計算、無ければ attributes だけ差し替え）・
  小節数不一致（提案なしマーク）に分ける。

主な構成:

* :func:`build_system_unit` -- 1 段分の入力（画像パス・小節ごとの現状 attributes/hash・rule マーク）を集める。
* :func:`render_structure_prompt` -- ``structure-verify-v1`` テンプレートを埋める。
* :func:`run_system`        -- 1 段の呼び出し（キャッシュ・検証・1 回の再試行）。
* :func:`run`                -- 対象の段全部を実行し、``phase1/ai-runs/<tag>/`` に保存する。
* :func:`synthesize_system_marks` -- AI の読み取りをフェーズ1マーク（仕様 §4.2）に変換する。
* :func:`promote`            -- ``ai-runs/<tag>/marks.json`` を ``phase1/marks.json`` に反映する。
"""

import copy
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from review import ai as ai_mod                                       # noqa: E402
from review.apply import (                                            # noqa: E402
    base_path_for, fold_decisions, load_decisions, load_manifest, manifest_part_names,
)
from review.score import Score, parse_frac                             # noqa: E402

# review.ai の例外はそのまま再利用する（bin/review_ai.py の共通ハンドラが
# ``ai_mod.AiError`` を捕まえる契約になっているため）。
AiError = ai_mod.AiError
CallLimitExceeded = ai_mod.CallLimitExceeded

#: repitch.py は別エージェントが実装中（本モジュールは触らない）。import に失敗したら、
#: 音部記号/調号の提案は「attributes/midAttributes だけ差し替え・voices は現状のまま」に
#: フォールバックする（マークの evidence.repitch を false にする）。
try:
    from review.repitch import reclef_cell                             # noqa: E402
    HAVE_REPITCH = True
except ImportError:
    reclef_cell = None
    HAVE_REPITCH = False

PROMPTS_DIR = ai_mod.PROMPTS_DIR
DEFAULT_MODEL = ai_mod.DEFAULT_MODEL

PROMPT_TEMPLATES = {"v1": "structure-verify-v1"}
VALID_PROMPT_VERSIONS = tuple(PROMPT_TEMPLATES)
DEFAULT_PROMPT_VERSION = "v1"

VALID_VERDICTS = ("ok", "wrong", "unreadable")

#: 拍子のスタックマーク／小節数マークの rule との一致判定で使う許容誤差なし
#: (Fraction 同士の厳密一致)。数値的な近似は行わない。


# --------------------------------------------------------------------------- JSON I/O

def _read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json_atomic(path, obj):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- systems/idx の対応

def parse_systems_spec(text):
    """``"1:2,1:3-4"`` -> ``[(1,2), (1,3), (1,4)]``（重複なし、sheet→systemの昇順）。"""
    out = set()
    if not text:
        return []
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        sheet_s, _, rest = piece.partition(":")
        sheet = int(sheet_s)
        if "-" in rest:
            lo, _, hi = rest.partition("-")
            for sysno in range(int(lo), int(hi) + 1):
                out.add((sheet, sysno))
        else:
            out.add((sheet, int(rest)))
    return sorted(out)


def all_systems(manifest):
    return sorted(set((s.get("sheet"), s.get("system")) for s in manifest.get("systems") or []))


def systems_for_idxs(manifest, idxs):
    """``idxs`` のどれかを含む段の ``(sheet, system)`` 一覧（昇順・重複なし）。"""
    idxs = set(idxs)
    out = set()
    for s in manifest.get("systems") or []:
        lo, hi = s.get("idxFrom"), s.get("idxTo")
        if lo is None or hi is None:
            continue
        if any(lo <= i <= hi for i in idxs):
            out.add((s.get("sheet"), s.get("system")))
    return sorted(out)


def _idx_range_for_system(manifest, sheet_no, system_no):
    for s in manifest.get("systems") or []:
        if s.get("sheet") == sheet_no and s.get("system") == system_no:
            return s.get("idxFrom"), s.get("idxTo")
    return None, None


# --------------------------------------------------------------------------- rule マーク

def _load_rule_marks(run_dir):
    path = os.path.join(run_dir, "phase1", "marks.json")
    doc = _read_json(path, {"marks": []})
    marks = doc.get("marks") if isinstance(doc, dict) else doc
    return [m for m in (marks or []) if m.get("source") == "rule"]


def _rule_marks_overlapping(rule_marks, idx_from, idx_to):
    out = []
    for m in rule_marks:
        sc = m.get("scope") or {}
        lo = sc.get("from")
        hi = sc.get("to", lo)
        if lo is None:
            continue
        if lo <= idx_to and hi >= idx_from:
            out.append(m)
    return out


def _rule_marks_at_idx(rule_marks, idx, category=None):
    out = []
    for m in rule_marks:
        sc = m.get("scope") or {}
        lo = sc.get("from")
        hi = sc.get("to", lo)
        if lo is None or not (lo <= idx <= hi):
            continue
        if category is not None and m.get("category") != category:
            continue
        out.append(m)
    return out


# --------------------------------------------------------------------------- Unit 組み立て

class StructureAiContext(object):
    """1 回の ``run`` 実行に必要な状態をまとめたもの（フェーズ 1 版）。"""

    def __init__(self, run_dir, tag, model=DEFAULT_MODEL, claude_bin=None, timeout=None,
                limit_calls=None, jobs=1, magick_bin=None, max_thinking_tokens=None,
                prompt_version=None):
        self.run_dir = run_dir
        self.tag = tag
        self.model = model
        self.claude_bin = claude_bin
        self.timeout = timeout
        self.limit_calls = limit_calls
        self.jobs = max(1, int(jobs or 1))
        self.magick_bin = magick_bin
        self.max_thinking_tokens = max_thinking_tokens
        self.prompt_version = prompt_version or DEFAULT_PROMPT_VERSION
        self.manifest = load_manifest(run_dir)
        self.part_names = manifest_part_names(self.manifest)
        self.part_ids = [p["id"] for p in self.manifest.get("parts") or []] \
            or sorted(self.part_names)
        self.cells_doc = _read_json(os.path.join(run_dir, "cells.json"), {"cells": {}, "stacks": {}})
        # フェーズ1にはベースが1つしか無い（manifest['source']['musicxml']。
        # apply.base_path_for(run_dir, 1) は phase<2 で常にこれを返す）。
        self.xml_path = base_path_for(run_dir, 1)
        self.sc = Score.load(self.xml_path)
        self.tag_dir = os.path.join(run_dir, "phase1", "ai-runs", tag)
        self.raw_dir = os.path.join(self.tag_dir, "raw")
        self.context_dir = os.path.join(self.tag_dir, "context")
        self._call_count = 0
        self._call_lock = threading.Lock()

    def note_call(self):
        with self._call_lock:
            self._call_count += 1
            n = self._call_count
        if self.limit_calls is not None and n > self.limit_calls:
            raise CallLimitExceeded(
                "--limit-calls %d を超えました（%d 回目の呼び出し）"
                % (self.limit_calls, n))

    @property
    def call_count(self):
        return self._call_count


def build_system_unit(ctx, sheet_no, system_no):
    """1 段分の Unit。段が manifest に無ければ None。"""
    idx_from, idx_to = _idx_range_for_system(ctx.manifest, sheet_no, system_no)
    if idx_from is None:
        return None
    idxs = list(range(idx_from, idx_to + 1))
    system_image = ai_mod.context_image_path(
        ctx.run_dir, ctx.manifest, sheet_no, system_no, ctx.context_dir,
        max_width=2400, magick_bin=ctx.magick_bin)
    stack_images = {}
    parts = {}
    for idx in idxs:
        stack = (ctx.cells_doc.get("stacks") or {}).get(str(idx))
        stack_images[idx] = (stack or {}).get("crops", {}).get("ai")
        for pid in ctx.part_ids:
            if idx >= ctx.sc.measure_count(pid):
                continue
            content = ctx.sc.cell_content(pid, idx)
            parts.setdefault(pid, {})[idx] = {
                "attributes": content["attributes"],
                "midAttributes": content["midAttributes"],
                "hash": ctx.sc.cell_hash(pid, idx),
            }
    if not parts:
        return None
    rule_marks = _rule_marks_overlapping(_load_rule_marks(ctx.run_dir), idx_from, idx_to)
    return {
        "sheet": sheet_no, "system": system_no, "idxFrom": idx_from, "idxTo": idx_to,
        "idxs": idxs, "systemImage": system_image, "stackImages": stack_images,
        "parts": parts, "ruleMarks": rule_marks,
    }


# --------------------------------------------------------------------------- プロンプト組み立て

def _mid_line(mid):
    if not mid:
        return "midAttributes: なし"
    parts = ["onset=%s:%s" % (m.get("onset"), m.get("clef")) for m in mid]
    return "midAttributes: " + ", ".join(parts)


def _measure_table_block(unit, part_names):
    lines = []
    for idx in unit["idxs"]:
        lines.append("- idx %d:" % idx)
        for pid in sorted(unit["parts"]):
            info = unit["parts"][pid].get(idx)
            if info is None:
                continue
            lines.append("    %s (%s): %s / %s"
                         % (pid, part_names.get(pid, pid),
                            ai_mod.attrs_line(info["attributes"]), _mid_line(info["midAttributes"])))
    return "\n".join(lines) if lines else "(小節がありません)"


def _stack_images_block(unit):
    lines = []
    for idx in unit["idxs"]:
        img = unit["stackImages"].get(idx)
        lines.append("     - idx %d: %s" % (idx, img or "(なし)"))
    return "\n".join(lines)


def _rule_marks_block(unit):
    if not unit["ruleMarks"]:
        return "(なし)"
    lines = []
    for m in unit["ruleMarks"]:
        sc = m.get("scope") or {}
        lines.append("- idx %s〜%s [%s] %s: %s"
                     % (sc.get("from"), sc.get("to"), m.get("category"),
                        ",".join(sc.get("parts") or []), m.get("reason")))
    return "\n".join(lines)


def render_structure_prompt(unit, part_names, prompt_version=None):
    prompt_version = prompt_version or DEFAULT_PROMPT_VERSION
    tpl_name = PROMPT_TEMPLATES[prompt_version]
    tpl = ai_mod.load_template(tpl_name)
    subst = {
        "sheet": str(unit["sheet"]), "system": str(unit["system"]),
        "idx_from": str(unit["idxFrom"]), "idx_to": str(unit["idxTo"]),
        "n_measures": str(len(unit["idxs"])),
        "system_image": unit["systemImage"] or "(なし)",
        "stack_images_block": _stack_images_block(unit),
        "measure_table_block": _measure_table_block(unit, part_names),
        "rule_marks_block": _rule_marks_block(unit),
    }
    prompt = tpl.safe_substitute(subst)
    images = [unit["systemImage"]] + [unit["stackImages"].get(idx) for idx in unit["idxs"]]
    images = [p for p in images if p]
    return prompt, tpl_name, images


# --------------------------------------------------------------------------- 出力の検証

def _validate_measure_record(rec, idx, pid):
    """1 (part, idx) 分の AI レコードを検証する。``(record_or_None, errors)``。"""
    if not isinstance(rec, dict):
        return None, ["%s idx%d: 結果がありません" % (pid, idx)]
    verdict = rec.get("verdict")
    if verdict not in VALID_VERDICTS:
        return None, ["%s idx%d: verdict が不正: %r" % (pid, idx, verdict)]
    if verdict == "wrong":
        attrs = rec.get("attributes")
        if not isinstance(attrs, dict):
            return None, ["%s idx%d: verdict=wrong なのに attributes がありません" % (pid, idx)]
    return rec, []


def validate_structure_result(obj, unit):
    """AI の JSON 全体を検証する。``(measure_count_obj, {(pid, idx): record}, errors)``。"""
    errors = []
    if not isinstance(obj, dict):
        return None, {}, ["JSON オブジェクトが取得できません"]
    mc = obj.get("measureCount")
    if not isinstance(mc, dict) or "match" not in mc:
        errors.append("measureCount がありません（{'match': bool, ...} が必要）")
        mc = mc if isinstance(mc, dict) else {}
    parts_obj = obj.get("parts")
    if not isinstance(parts_obj, dict):
        errors.append("JSON に 'parts' がありません")
        parts_obj = {}
    records = {}
    for pid in unit["parts"]:
        part_obj = parts_obj.get(pid)
        measures = (part_obj or {}).get("measures") if isinstance(part_obj, dict) else None
        if not isinstance(measures, dict):
            errors.append("%s: 'measures' がありません" % pid)
            measures = {}
        for idx in unit["parts"][pid]:
            rec = measures.get(str(idx), measures.get(idx))
            validated, errs = _validate_measure_record(rec, idx, pid)
            errors.extend(errs)
            records[(pid, idx)] = validated
    return mc, records, errors


# --------------------------------------------------------------------------- キャッシュ署名

def _cell_hashes(unit):
    out = {}
    for pid, byidx in unit["parts"].items():
        for idx, info in byidx.items():
            out["%s:%d" % (pid, idx)] = info["hash"]
    return out


def _signature(unit, model, prompt_version, max_thinking_tokens=None):
    return {"model": model, "promptVersion": prompt_version,
            "cellHashes": _cell_hashes(unit), "maxThinkingTokens": max_thinking_tokens}


def _attempts_ever_succeeded(data):
    for a in data.get("attempts") or []:
        if a.get("ok"):
            return True
    return False


def _cached_raw(raw_path, signature):
    data = _read_json(raw_path)
    if data is None:
        return None
    sig2 = {"model": data.get("model"), "promptVersion": data.get("promptVersion"),
            "cellHashes": data.get("cellHashes"), "maxThinkingTokens": data.get("maxThinkingTokens")}
    if sig2 != signature:
        return None
    if not _attempts_ever_succeeded(data):
        return None
    return data


# --------------------------------------------------------------------------- 1 段の実行

def _attempt(ctx, prompt_text):
    ctx.note_call()
    return ai_mod.call_claude(prompt_text, cwd=ctx.run_dir, model=ctx.model,
                              claude_bin=ctx.claude_bin, timeout=ctx.timeout,
                              max_thinking_tokens=ctx.max_thinking_tokens)


def _run_structure_prompt_with_retry(ctx, unit, prompt_text):
    """1 回呼び出し、パース/検証エラーがあれば 1 回だけ再試行する。

    戻り値: ``(measure_count, records, attempts)``。``records`` は
    ``{(pid, idx): record_or_None}``（None は unreadable 相当として扱われる）。
    """
    attempts = []
    attempt1 = _attempt(ctx, prompt_text)
    attempts.append(attempt1)
    parsed = None
    parse_error = None
    if attempt1["ok"]:
        try:
            parsed = ai_mod.extract_json_object(attempt1["text"] or "")
        except ValueError as exc:
            parse_error = str(exc)
    else:
        parse_error = attempt1.get("error")

    mc, records, errors = (validate_structure_result(parsed, unit)
                           if parsed is not None else (None, {}, ["JSON がありません"]))
    needs_retry = parsed is None or bool(errors)

    if needs_retry:
        problems = []
        if parse_error:
            problems.append("前回の呼び出しに失敗しました: %s" % parse_error)
        problems.extend(errors)
        retry_prompt = (prompt_text
                        + "\n\n---\n前回の出力に問題がありました。以下を直して、"
                          "もう一度、指示どおり JSON 1個だけを出力してください:\n"
                        + "\n".join("- %s" % p for p in problems))
        attempt2 = _attempt(ctx, retry_prompt)
        attempts.append(attempt2)
        if attempt2["ok"]:
            try:
                parsed2 = ai_mod.extract_json_object(attempt2["text"] or "")
                mc2, records2, errors2 = validate_structure_result(parsed2, unit)
                mc, records, errors = mc2, records2, errors2
                parse_error = None
            except ValueError as exc:
                parse_error = "再試行後も解析できません: %s" % exc
        else:
            parse_error = "再試行も失敗しました: %s" % attempt2.get("error")

    # 検証に失敗したまま残った (part, idx) は unreadable 相当の record にする。
    final_records = {}
    for pid in unit["parts"]:
        for idx in unit["parts"][pid]:
            rec = records.get((pid, idx))
            if rec is None:
                final_records[(pid, idx)] = {
                    "verdict": "unreadable", "confidence": 0.0,
                    "reason": "解析/検証に失敗: %s" % (parse_error or "結果がありません"),
                }
            else:
                final_records[(pid, idx)] = rec
    if mc is None:
        mc = {"match": True, "observedCount": len(unit["idxs"]),
             "reason": "measureCount が取得できませんでした（既定で一致扱い）"}
    return mc, final_records, attempts


def run_system(ctx, sheet_no, system_no, unit=None):
    """1 段を実行する（キャッシュ・検証・再試行込み）。raw ファイルを書く。"""
    unit = unit or build_system_unit(ctx, sheet_no, system_no)
    if unit is None:
        return {"sheet": sheet_no, "system": system_no, "skipped": True,
                "reason": "no such system or no cells"}

    prompt_text, prompt_version, images = render_structure_prompt(
        unit, ctx.part_names, prompt_version=ctx.prompt_version)
    signature = _signature(unit, ctx.model, prompt_version, ctx.max_thinking_tokens)
    raw_path = os.path.join(ctx.raw_dir, "system-%d-%d.json" % (sheet_no, system_no))

    cached = _cached_raw(raw_path, signature)
    if cached is not None:
        return {"sheet": sheet_no, "system": system_no, "cached": True,
                "measureCount": cached["measureCount"],
                "records": _records_from_raw(cached["records"]),
                "durationMsTotal": 0, "costUsdTotal": 0.0, "callCount": 0, "raw": cached}

    t0 = time.time()
    mc, records, attempts = _run_structure_prompt_with_retry(ctx, unit, prompt_text)
    duration_total = int((time.time() - t0) * 1000)
    cost_total = sum(a.get("costUsd") or 0.0 for a in attempts if a.get("ok"))

    raw_doc = {
        "sheet": sheet_no, "system": system_no, "model": ctx.model,
        "maxThinkingTokens": ctx.max_thinking_tokens, "promptVersion": prompt_version,
        "cellHashes": _cell_hashes(unit), "prompt": prompt_text, "images": images,
        "attempts": [dict(a) for a in attempts],
        "measureCount": mc, "records": _records_to_raw(records),
        "durationMsTotal": duration_total, "costUsdTotal": cost_total, "callCount": len(attempts),
    }
    _write_json_atomic(raw_path, raw_doc)
    return {"sheet": sheet_no, "system": system_no, "cached": False, "measureCount": mc,
            "records": records, "durationMsTotal": duration_total, "costUsdTotal": cost_total,
            "callCount": len(attempts), "raw": raw_doc}


def _records_to_raw(records):
    """``{(pid, idx): rec}`` -> JSON 可能な ``{"pid:idx": rec}``。"""
    return dict(("%s:%d" % k, v) for k, v in records.items())


def _records_from_raw(raw_records):
    out = {}
    for key, rec in (raw_records or {}).items():
        pid, _, idx_s = key.partition(":")
        out[(pid, int(idx_s))] = rec
    return out


# --------------------------------------------------------------------------- マーク合成

class MarkIdAllocator(object):
    """``p1-{idx:04d}-{part|ALL}-a{n}``（n は (idx, part_token) ごとに数える）。"""

    def __init__(self):
        self._n = {}

    def next(self, idx, part_token):
        key = (idx, part_token)
        n = self._n.get(key, 0) + 1
        self._n[key] = n
        return "p1-%04d-%s-a%d" % (idx, part_token, n)


CATEGORY_FOR_FIELD = {"time": "time-signature", "key": "key-signature", "clef": "clef"}
CATEGORY_PRIORITY = ["time-signature", "key-signature", "clef"]


def _attr_diff_fields(current_attrs, ai_attrs):
    fields = []
    if (current_attrs.get("time"), current_attrs.get("timeSymbol")) != \
            (ai_attrs.get("time"), ai_attrs.get("timeSymbol")):
        fields.append("time")
    if current_attrs.get("key") != ai_attrs.get("key"):
        fields.append("key")
    if current_attrs.get("clef") != ai_attrs.get("clef"):
        fields.append("clef")
    return fields


def _norm_mid(mid):
    out = []
    for m in mid or []:
        out.append(tuple(sorted((k, v) for k, v in m.items() if k != "index")))
    return out


def _category_for(fields, mid_changed):
    cats = set(CATEGORY_FOR_FIELD[f] for f in fields)
    if mid_changed:
        cats.add("clef")
    for c in CATEGORY_PRIORITY:
        if c in cats:
            return c
    return "other"


def _proposal_attributes(ai_attrs, fallback):
    return {"time": ai_attrs.get("time", fallback.get("time")),
            "timeSymbol": ai_attrs.get("timeSymbol", fallback.get("timeSymbol")),
            "key": ai_attrs.get("key", fallback.get("key")),
            "clef": ai_attrs.get("clef", fallback.get("clef"))}


def _fallback_content(current_content, new_attributes, new_mid):
    content = copy.deepcopy(current_content)
    content["attributes"] = dict(new_attributes)
    content["midAttributes"] = copy.deepcopy(new_mid)
    return content


def _build_clef_key_content(ctx, pid, idx, new_attributes, new_mid, needs_repitch):
    """クレフ/調号セルマークの提案 CellContent を作る。``(content, repitch_used, warnings)``。

    ``needs_repitch`` が True で ``review.repitch.reclef_cell`` が使えれば、それを呼んで
    音高を付け替える。使えない、または呼び出しが失敗したら「attributes/midAttributes
    だけ差し替え・voices は現状のまま」にフォールバックする（この関数が例外を投げることは
    ない——1セルの repitch 失敗で run 全体を止めないため）。
    """
    current_content = ctx.sc.cell_content(pid, idx)
    if needs_repitch and HAVE_REPITCH:
        try:
            result = reclef_cell(ctx.sc, pid, idx, new_attributes, new_mid_attributes=new_mid)
            return result["content"], True, list(result.get("warnings") or [])
        except Exception as exc:                                      # noqa: BLE001
            fallback = _fallback_content(current_content, new_attributes, new_mid)
            return fallback, False, ["repitch failed: %s" % exc]
    return _fallback_content(current_content, new_attributes, new_mid), False, []


def _make_mark(mark_id, scope_parts, idx_from, idx_to, base_hash, category, confidence,
              reason, evidence, proposal, source):
    return {
        "id": mark_id, "phase": "structure",
        "scope": {"parts": list(scope_parts), "from": idx_from, "to": idx_to},
        "baseHash": base_hash, "source": source, "category": category,
        "confidence": round(float(confidence), 3) if confidence is not None else None,
        "reason": reason, "evidence": evidence, "proposal": proposal, "supersedes": None,
    }


def _time_total_quarters(time_str):
    if not time_str:
        return None
    beats, _, beat_type = str(time_str).partition("/")
    try:
        return Fraction(int(beats) * 4, int(beat_type))
    except (ValueError, ZeroDivisionError):
        return None


def _time_signature_rule_agreement(ctx, idx, parts, new_time):
    """新しい拍子の合計拍数が、その idx で実際に埋まっている拍数と一致するパートが
    あるかどうか（=既存ノートがそのままその拍子にぴったり収まる、という交差確認）。"""
    total = _time_total_quarters(new_time)
    if total is None:
        return False
    for pid in parts:
        if idx >= ctx.sc.measure_count(pid):
            continue
        st = ctx.sc.fill_status(pid, idx)
        try:
            actual = parse_frac(st.get("actual"))
        except (ValueError, ZeroDivisionError, TypeError):
            continue
        if actual == total:
            return True
    return False


def synthesize_system_marks(ctx, unit, measure_count, records, allocator):
    """1 段のマーク合成。``(marks, disagreements)``。"""
    marks = []
    disagreements = []

    # -- 小節数の不一致 -----------------------------------------------------
    xml_count = len(unit["idxs"])
    observed = measure_count.get("observedCount")
    match = measure_count.get("match")
    mismatch = (match is False) or (observed is not None and observed != xml_count)
    if mismatch:
        if observed is not None and observed > xml_count:
            category = "measure-split"
        elif observed is not None and observed < xml_count:
            category = "measure-merge"
        else:
            category = "measure-extra"
        confidence = measure_count.get("confidence")
        if confidence is None:
            confidence = 0.5
        reason = measure_count.get("reason") or "段の小節数がXMLと一致しない疑い"
        rule_candidates = [m for m in unit["ruleMarks"]
                           if m.get("category") in ("measure-split", "measure-merge", "measure-extra")]
        base_hash = {}
        for pid in ctx.part_ids:
            for idx in unit["idxs"]:
                if pid in unit["parts"] and idx in unit["parts"][pid]:
                    base_hash["%s:%d" % (pid, idx)] = unit["parts"][pid][idx]["hash"]
        evidence = {"model": ctx.model, "promptVersion": ctx.prompt_version,
                   "system": [unit["sheet"], unit["system"]],
                   "crop": unit["systemImage"], "observedCount": observed, "xmlCount": xml_count}
        if rule_candidates:
            rc = rule_candidates[0]
            agree = rc.get("category") == category
            confidence = min(0.9, confidence + 0.15) if agree else max(0.2, confidence - 0.15)
            reason = reason + ("；rule(%s)と一致: %s" if agree else
                               "；rule(%s)とカテゴリが食い違う(要確認): %s") \
                % (rc.get("category"), rc.get("reason"))
            evidence["absorbedRuleMarks"] = [rc.get("id")]
            source = "ai+rule"
        else:
            source = "ai"
        mid = allocator.next(unit["idxFrom"], "ALL")
        marks.append(_make_mark(mid, ctx.part_ids, unit["idxFrom"], unit["idxTo"], base_hash,
                                category, confidence, reason, evidence, None, source))

    # -- パートごとの diff を集める ------------------------------------------
    diffs_by_idx = {}
    for pid in sorted(unit["parts"]):
        for idx in unit["idxs"]:
            info = unit["parts"][pid].get(idx)
            if info is None:
                continue
            rec = records.get((pid, idx))
            if rec is None:
                continue
            if rec.get("verdict") == "unreadable":
                base_hash = {"%s:%d" % (pid, idx): info["hash"]}
                evidence = {"model": ctx.model, "promptVersion": ctx.prompt_version,
                           "crop": unit["stackImages"].get(idx)}
                mid = allocator.next(idx, pid)
                marks.append(_make_mark(mid, [pid], idx, idx, base_hash, "other",
                                        rec.get("confidence") or 0.0,
                                        rec.get("reason") or "AI が判読不能と回答しました",
                                        evidence, None, "ai"))
                continue
            if rec.get("verdict") != "wrong":
                continue
            ai_attrs = rec.get("attributes") or {}
            ai_mid = rec.get("midAttributes") or []
            fields = _attr_diff_fields(info["attributes"], ai_attrs)
            mid_changed = _norm_mid(info["midAttributes"]) != _norm_mid(ai_mid)
            if not fields and not mid_changed:
                continue
            diffs_by_idx.setdefault(idx, {})[pid] = {
                "fields": fields, "midChanged": mid_changed, "aiAttrs": ai_attrs, "aiMid": ai_mid,
                "confidence": rec.get("confidence"), "reason": rec.get("reason"),
            }

    # AI が問題なしと言った (idx, part 集合) を rule と突き合わせて disagreements に積む。
    time_rule_marks = [m for m in unit["ruleMarks"] if m.get("category") == "time-signature"]
    for rm in time_rule_marks:
        sc = rm.get("scope") or {}
        lo, hi = sc.get("from"), sc.get("to", sc.get("from"))
        rule_parts = sc.get("parts") or []
        ok_reasons = []
        any_ok = False
        any_diff = False
        for idx in range(lo, hi + 1):
            for pid in rule_parts:
                rec = records.get((pid, idx))
                if rec is None:
                    continue
                if idx in diffs_by_idx and pid in diffs_by_idx[idx]:
                    any_diff = True
                elif rec.get("verdict") in ("ok", None):
                    any_ok = True
                    if rec.get("reason"):
                        ok_reasons.append("%s idx%d: %s" % (pid, idx, rec["reason"]))
        if any_ok and not any_diff:
            disagreements.append({"ruleMarkId": rm.get("id"), "part": "ALL",
                                  "idx": lo, "aiReason": "; ".join(ok_reasons)})

    # -- 拍子（スタックマーク優先） ------------------------------------------
    for idx, diffs in sorted(diffs_by_idx.items()):
        present_parts = [pid for pid in ctx.part_ids
                         if pid in unit["parts"] and idx in unit["parts"][pid]]
        stackable = (
            len(present_parts) > 1
            and set(diffs) == set(present_parts)
            and all(d["fields"] == ["time"] and not d["midChanged"] for d in diffs.values())
            and len(set((d["aiAttrs"].get("time"), d["aiAttrs"].get("timeSymbol"))
                        for d in diffs.values())) == 1
        )
        if not stackable:
            continue
        confidences = [d["confidence"] for d in diffs.values() if d["confidence"] is not None]
        confidence = (sum(confidences) / len(confidences)) if confidences else 0.6
        d0 = diffs[present_parts[0]]
        reason = d0["reason"] or "拍子記号の食い違い"
        base_hash = {"%s:%d" % (pid, idx): unit["parts"][pid][idx]["hash"] for pid in present_parts}
        evidence = {"model": ctx.model, "promptVersion": ctx.prompt_version,
                   "crop": unit["stackImages"].get(idx)}
        rule_here = _rule_marks_at_idx(unit["ruleMarks"], idx, category="time-signature")
        source = "ai"
        if rule_here:
            rc = rule_here[0]
            agree = _time_signature_rule_agreement(ctx, idx, present_parts, d0["aiAttrs"].get("time"))
            confidence = min(0.95, confidence + 0.2) if agree else max(0.2, confidence - 0.2)
            reason = reason + ("；rule指摘(%s)と一致: %s" if agree else
                               "；rule指摘(%s)と数値が一致しない(要確認): %s") \
                % (rc.get("id"), rc.get("reason"))
            evidence["absorbedRuleMarks"] = [rc.get("id")]
            source = "ai+rule"
        proposal_measures = {}
        for pid in present_parts:
            d_pid = diffs[pid]
            content = ctx.sc.cell_content(pid, idx)
            # 各パートの attributes.time/timeSymbol だけを差し替える。key/clef は
            # パートごとに違いうる（例: P3 は他パートと違う clef）ので、他パートの
            # 値で上書きしないこと（d0 ではなく必ずそのパート自身の diff を使う）。
            attrs = dict(content["attributes"])
            attrs["time"] = d_pid["aiAttrs"].get("time")
            attrs["timeSymbol"] = d_pid["aiAttrs"].get("timeSymbol")
            content["attributes"] = attrs
            proposal_measures[pid] = [content]
        mid = allocator.next(idx, "ALL")
        marks.append(_make_mark(mid, present_parts, idx, idx, base_hash, "time-signature",
                                confidence, reason, evidence, {"measures": proposal_measures},
                                source))
        for pid in present_parts:
            del diffs[pid]

    # -- 残り（音部記号/調号、単独パートの拍子変更など）はパート別セルマーク -------
    for idx, diffs in sorted(diffs_by_idx.items()):
        for pid, d in sorted(diffs.items()):
            category = _category_for(d["fields"], d["midChanged"])
            needs_repitch = ("clef" in d["fields"]) or d["midChanged"]
            info = unit["parts"][pid][idx]
            new_attributes = _proposal_attributes(d["aiAttrs"], info["attributes"])
            new_mid = list(d["aiMid"])
            content, repitch_used, warnings = _build_clef_key_content(
                ctx, pid, idx, new_attributes, new_mid, needs_repitch)
            reason = d["reason"] or "属性の食い違い"
            evidence = {"model": ctx.model, "promptVersion": ctx.prompt_version,
                       "crop": unit["stackImages"].get(idx)}
            if needs_repitch:
                evidence["repitch"] = repitch_used
                if not repitch_used:
                    reason = reason + "（音部記号/調号のみ差し替え。音高の再計算(repitch)は" \
                        "未実施のため voices は現状のまま。要確認）"
                if warnings:
                    reason = reason + " repitch警告: " + "; ".join(str(w) for w in warnings)
            base_hash = {"%s:%d" % (pid, idx): info["hash"]}
            confidence = d["confidence"] if d["confidence"] is not None else 0.5
            mid_id = allocator.next(idx, pid)
            marks.append(_make_mark(mid_id, [pid], idx, idx, base_hash, category, confidence,
                                    reason, evidence, {"measures": {pid: [content]}}, "ai"))

    return marks, disagreements


# --------------------------------------------------------------------------- raw からの再合成

def _resynth_marks(ctx, write=True):
    allocator = MarkIdAllocator()
    all_marks = []
    all_disagreements = []
    systems_done = []
    total_calls = 0
    total_duration = 0
    total_cost = 0.0

    raw_files = []
    if os.path.isdir(ctx.raw_dir):
        raw_files = sorted(f for f in os.listdir(ctx.raw_dir)
                           if f.startswith("system-") and f.endswith(".json"))
    for fname in raw_files:
        m = re.match(r"^system-(\d+)-(\d+)\.json$", fname)
        if not m:
            continue
        sheet_no, system_no = int(m.group(1)), int(m.group(2))
        data = _read_json(os.path.join(ctx.raw_dir, fname))
        if data is None:
            continue
        unit = build_system_unit(ctx, sheet_no, system_no)
        if unit is None:
            continue
        records = _records_from_raw(data.get("records"))
        measure_count = data.get("measureCount") or {"match": True}
        marks, disagreements = synthesize_system_marks(ctx, unit, measure_count, records, allocator)
        all_marks.extend(marks)
        all_disagreements.extend(disagreements)
        systems_done.append([sheet_no, system_no])
        total_calls += data.get("callCount") or 0
        total_duration += data.get("durationMsTotal") or 0
        total_cost += data.get("costUsdTotal") or 0.0

    marks_doc = {"version": 1, "phase": "structure", "marks": all_marks,
                "disagreements": all_disagreements}
    stats = {"systems": systems_done, "totalCalls": total_calls,
             "totalDurationMs": total_duration, "totalCostUsd": total_cost,
             "markCount": len(all_marks), "disagreementCount": len(all_disagreements)}
    if write:
        _write_json_atomic(os.path.join(ctx.tag_dir, "marks.json"), marks_doc)
    return marks_doc, stats


def prompt_version_tag_for_template(template_name):
    """テンプレート名（raw の ``promptVersion``、例 ``"structure-verify-v1"``）から
    版タグ（``"v1"``）を逆引きする。見つからなければ ``None``。"""
    for tag, tpl in PROMPT_TEMPLATES.items():
        if tpl == template_name:
            return tag
    return None


def _tag_config_of(ctx):
    """この ``ctx`` で実行すると raw に残るはずの「tag の設定」。raw の
    ``promptVersion`` はテンプレート名（例 ``"structure-verify-v1"``）で保存される
    ので、比較もテンプレート名で行う（``ctx.prompt_version`` は版タグ ``"v1"``）。"""
    tpl_name = PROMPT_TEMPLATES.get(ctx.prompt_version, ctx.prompt_version)
    return {"model": ctx.model, "promptVersion": tpl_name,
            "maxThinkingTokens": ctx.max_thinking_tokens}


def _derive_tag_config(raw_dir):
    if not os.path.isdir(raw_dir):
        return None
    config = None
    culprit = None
    for name in sorted(os.listdir(raw_dir)):
        if not (name.startswith("system-") and name.endswith(".json")):
            continue
        data = _read_json(os.path.join(raw_dir, name))
        if not data:
            continue
        have = {"model": data.get("model"), "promptVersion": data.get("promptVersion"),
               "maxThinkingTokens": data.get("maxThinkingTokens")}
        if config is None:
            config, culprit = have, name
        elif have != config:
            raise AiError("tag の raw ファイル間で設定が食い違っています（%s: %r と %s: %r）。"
                          % (culprit, config, name, have))
    return config


def _ensure_tag_config_matches(ctx):
    existing = _derive_tag_config(ctx.raw_dir)
    if existing is None:
        return
    want = _tag_config_of(ctx)
    if existing != want:
        raise AiError(
            "tag '%s' は既に別の設定で実行されています（既存: %r、今回の指定: %r）。"
            "別の --tag を使うか、モデル/プロンプト版/--max-thinking-tokens を"
            "既存の実行と揃えてください。" % (ctx.tag, existing, want))


def _write_meta(ctx, run_entry=None):
    _marks_doc, agg = _resynth_marks(ctx, write=True)
    existing_meta = _read_json(os.path.join(ctx.tag_dir, "meta.json"), {}) or {}
    history = list(existing_meta.get("runs") or [])
    if run_entry is not None:
        history.append(run_entry)
    meta = {"tag": ctx.tag, "phase": 1, "config": _tag_config_of(ctx),
           "systems": agg["systems"], "totalCalls": agg["totalCalls"],
           "totalDurationMs": agg["totalDurationMs"], "totalCostUsd": agg["totalCostUsd"],
           "markCount": agg["markCount"], "disagreementCount": agg["disagreementCount"],
           "runs": history}
    _write_json_atomic(os.path.join(ctx.tag_dir, "meta.json"), meta)
    return meta


# --------------------------------------------------------------------------- run / resynth / promote

def run(ctx, systems_list, dry_run=False):
    """対象の段（``[(sheet, system), ...]``）を実行し、tag 全体の marks.json/meta.json を作り直す。"""
    _ensure_tag_config_matches(ctx)
    started = time.time()
    if dry_run:
        out = []
        for sheet_no, system_no in systems_list:
            unit = build_system_unit(ctx, sheet_no, system_no)
            if unit is None:
                out.append({"sheet": sheet_no, "system": system_no, "skipped": True})
                continue
            prompt, prompt_version, images = render_structure_prompt(
                unit, ctx.part_names, prompt_version=ctx.prompt_version)
            out.append({"sheet": sheet_no, "system": system_no, "promptVersion": prompt_version,
                       "images": images, "promptChars": len(prompt)})
        return {"dryRun": True, "systems": out}

    per_system = []
    if ctx.jobs > 1:
        with ThreadPoolExecutor(max_workers=ctx.jobs) as ex:
            futures = {ex.submit(run_system, ctx, sheet_no, system_no): (sheet_no, system_no)
                      for sheet_no, system_no in systems_list}
            results = {}
            for fut in futures:
                key = futures[fut]
                results[key] = fut.result()
        per_system = [results[k] for k in systems_list]
    else:
        for sheet_no, system_no in systems_list:
            per_system.append(run_system(ctx, sheet_no, system_no))

    this_run_duration = sum(r.get("durationMsTotal") or 0 for r in per_system if not r.get("skipped"))
    this_run_cost = sum(r.get("costUsdTotal") or 0.0 for r in per_system if not r.get("skipped"))
    n_attempted = sum(1 for r in per_system if not r.get("skipped"))
    n_cached = sum(1 for r in per_system if r.get("cached"))

    run_entry = {"systems": [list(s) for s in systems_list], "startedAt": started,
                "finishedAt": time.time(), "totalCalls": ctx.call_count,
                "totalDurationMs": this_run_duration, "totalCostUsd": this_run_cost,
                "cacheHits": n_cached, "cacheMisses": n_attempted - n_cached}
    meta = _write_meta(ctx, run_entry=run_entry)
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"))
    return {"meta": meta, "marks": marks_doc, "systems": per_system}


def resynth(run_dir, tag):
    """呼び出しなしで、tag の raw/ から marks.json/meta.json を作り直す。"""
    tag_dir = os.path.join(run_dir, "phase1", "ai-runs", tag)
    raw_dir = os.path.join(tag_dir, "raw")
    config = _derive_tag_config(raw_dir)
    if config is None:
        raise AiError("tag '%s' に raw がありません: %s" % (tag, raw_dir))
    prompt_version = prompt_version_tag_for_template(config.get("promptVersion")) \
        or DEFAULT_PROMPT_VERSION
    ctx = StructureAiContext(run_dir, tag, model=config["model"],
                             max_thinking_tokens=config.get("maxThinkingTokens"),
                             prompt_version=prompt_version)
    meta = _write_meta(ctx, run_entry=None)
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"))
    return {"meta": meta, "marks": marks_doc}


def promote(run_dir, tag):
    """``phase1/ai-runs/<tag>/marks.json`` を ``phase1/marks.json`` に反映する
    （rule と統合、既存の ai/ai+rule マークは入れ替え）。"""
    tag_marks_path = os.path.join(run_dir, "phase1", "ai-runs", tag, "marks.json")
    tag_doc = _read_json(tag_marks_path)
    if tag_doc is None:
        raise AiError("run の結果がありません: %s" % tag_marks_path)
    new_ai_marks = tag_doc.get("marks") or []
    disagreements = tag_doc.get("disagreements") or []

    marks_path = os.path.join(run_dir, "phase1", "marks.json")
    doc = _read_json(marks_path, {"version": 1, "phase": "structure", "marks": []})
    existing = doc.get("marks") or []

    covered_cells = set()
    absorbed_rule_ids = set()
    for m in new_ai_marks:
        sc = m.get("scope") or {}
        for pid in sc.get("parts") or []:
            for i in range(sc.get("from", 0), sc.get("to", sc.get("from", 0)) + 1):
                covered_cells.add("%s:%d" % (pid, i))
        absorbed_rule_ids.update((m.get("evidence") or {}).get("absorbedRuleMarks") or [])

    disagree_by_mark = {}
    for d in disagreements:
        disagree_by_mark.setdefault(d.get("ruleMarkId"), []).append(d)

    kept = []
    for m in existing:
        if m.get("id") in absorbed_rule_ids:
            continue
        if m.get("source") in ("ai", "ai+rule"):
            sc = m.get("scope") or {}
            cells = set("%s:%d" % (pid, i)
                       for pid in sc.get("parts") or []
                       for i in range(sc.get("from", 0), sc.get("to", sc.get("from", 0)) + 1))
            if cells & covered_cells:
                continue
        m = copy.deepcopy(m)
        if m.get("id") in disagree_by_mark:
            m["aiDisagrees"] = True
            m["aiDisagreements"] = disagree_by_mark[m["id"]]
        kept.append(m)

    merged = kept + list(new_ai_marks)
    merged.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    out_doc = {"version": 1, "phase": "structure", "marks": merged}
    _write_json_atomic(marks_path, out_doc)
    return out_doc
