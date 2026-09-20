#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/ai.py -- AI 校正レビュー（フェーズ 2・音符）の実行ハーネス。

Python 3.8 / stdlib のみ。``claude -p`` をスタック（1 小節×全パート）ごとに起動し、
読み取り結果を集めてマークに変換する。仕様は ``docs/specs/review-tool.md`` §6 と
``docs/specs/review-ai.md``。

使い方（CLI は ``bin/review_ai.py``）::

    from review.ai import AiContext, run, promote
    ctx = AiContext('review/korngold_quartet/p1-4', 'smoke',
                    mode='verify', model='sonnet', guides=False)
    summary = run(ctx, [5, 7, 8])
    promote('review/korngold_quartet/p1-4', 'smoke')

主な構成:

* :func:`build_stack_unit`  -- 1 idx 分の入力（画像パス・現状の CellContent・タイ・attributes）を集める。
* :func:`render_prompt`     -- モードに応じてテンプレートを埋める。
* :func:`call_claude`       -- ``claude -p --output-format json`` を 1 回起動する（差し替え可能な低レベル関数）。
* :func:`run_stack`         -- 1 idx の呼び出し（キャッシュ・検証・1 回の再試行）。
* :func:`run`               -- 対象 idx 全部を実行し、``ai-runs/<tag>/`` に保存する。
* :func:`synthesize_marks`  -- AI の読み取りをマーク（仕様 §4.2）に変換する。
* :func:`promote`           -- ``ai-runs/<tag>/marks.json`` を ``phase2/marks.json`` に反映する。
"""

import copy
import json
import os
import re
import string
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

_BIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from review import evtext                                             # noqa: E402
from review import guides as guides_mod                                # noqa: E402
from review.apply import (                                            # noqa: E402
    fold_decisions, load_decisions, load_manifest, manifest_part_names,
)
from review.score import Score, parse_frac, voice_sort_key             # noqa: E402

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")

DEFAULT_CLAUDE_BIN = os.environ.get("REVIEW_CLAUDE_BIN", "claude")
#: 実測（配線確認、2026-09-19）で 1 スタック 300〜365 秒かかったため、既定を 600 秒にする。
DEFAULT_TIMEOUT_SEC = float(os.environ.get("REVIEW_AI_TIMEOUT", "600"))
DEFAULT_MODEL = "sonnet"

VALID_MODES = ("verify", "transcribe", "twopass")
VALID_VERDICTS = ("ok", "wrong", "unreadable")

APPEND_SYSTEM_PROMPT = (
    "あなたは MusicXML 校正のための画像照合タスクを行っています。"
    "指示された Read ツールで画像を実際に読み、指示された JSON 形式で結果だけを簡潔に出力してください。"
    "JSON の前後に長い説明文は書かないでください。"
)

EVENT_FORMAT_HELP = """\
1行 = 1つの「発音の束」（和音はまとめて1行）。空白区切り、先頭4つは必須、残りは任意（順不同）。

    v<声部番号> @<小節頭からのオンセット> <音名> <音価> [連符 actual:normal] [grace] [tie=...] [dur=...]

  - `@<オンセット>`: 小節頭からの位置。4分音符=1（例 `@0` `@1/2` `@3/2` `@11/4`）
  - `<音名>`: 休符は `R`。和音は低い方から `+` で連結（例 `Eb3+Bb3`）。
    音名は `step + 臨時記号(#, ##, b, bb) + オクターブ数字`（例 `Bb4` `F#3` `C5`）
  - `<音価>`: `whole` `half` `quarter` `eighth` `16th` `32nd` `64th` など。付点は末尾に `.` を
    重ねる（`eighth.` = 付点8分）。全休符は `measure-rest`（このときは `dur=<小節の長さ>` が必須）。
    連符（3連符など）で `type` から音価が一意に決まらない場合や、`type` が判断できない
    場合だけ `dur=<4分音符単位の分数>` を明示してください（普段は不要です）。
  - `[actual:normal]`: 連符（例 3連符なら `3:2`）。無ければ省略。
  - `[tie=start|stop|stop+start]`: タイ。和音の一部の音だけタイが違う場合は
    `tie(Eb3)=start,tie(Bb3)=stop` のように音名ごとに書く。
  - `[grace]`: 装飾音（オンセットを進めない）。

例:
    v1 @0   Bb4 eighth
    v1 @1/2 Eb3+Bb3 eighth tie=start
    v1 @1   Eb3+Bb3 quarter tie=stop
"""


# --------------------------------------------------------------------------- ユーティリティ

def parse_idx_spec(text, valid=None):
    """``"5-8,12"`` -> ``[5,6,7,8,12]``（重複なし、昇順）。``valid`` があればその集合に絞る。"""
    if not text:
        return sorted(valid) if valid is not None else []
    out = set()
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        if "-" in piece:
            lo, _, hi = piece.partition("-")
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(piece))
    if valid is not None:
        out &= set(valid)
    return sorted(out)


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


class AiError(Exception):
    pass


class CallLimitExceeded(AiError):
    pass


# --------------------------------------------------------------------------- JSON 抽出

def extract_json_object(text):
    """テキストから最初にパースできる JSON オブジェクトを取り出す。

    前後に説明文が混じっていても、``{`` の出現位置を順に試して
    ``json.JSONDecoder.raw_decode`` でパースを試みる。見つからなければ ValueError。
    """
    if not text:
        raise ValueError("空の出力です")
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            obj, _end = decoder.raw_decode(text, start)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        start = text.find("{", start + 1)
    raise ValueError("JSON オブジェクトが見つかりません")


# --------------------------------------------------------------------------- claude -p 呼び出し

#: 思考量の上限を渡す環境変数。``claude`` 本体（2.1.276）を static に確認した結果:
#: ``process.env.MAX_THINKING_TOKENS`` を直接読み、``jl()`` でパースした値が
#: 0 より大きければ ``{type:"enabled", budgetTokens: te}``、``0`` なら
#: ``{type:"disabled"}``（思考を切る）として渡している（認識される環境変数の一覧
#: にも ``"MAX_THINKING_TOKENS"`` が含まれる）。``--help`` には出てこないが、
#: ソース上は実在する。**この確認は claude バイナリの静的な文字列解析によるもので、
#: 実際に -p で呼んで効果を確かめてはいない**（今回の修正では実呼び出しを行っていないため）。
MAX_THINKING_TOKENS_ENV = "MAX_THINKING_TOKENS"


def build_claude_cmd(model, claude_bin=None, extra_dirs=None):
    cmd = [claude_bin or DEFAULT_CLAUDE_BIN, "-p", "--output-format", "json",
           "--model", model, "--tools", "Read", "--allowedTools", "Read",
           "--safe-mode", "--no-session-persistence",
           "--append-system-prompt", APPEND_SYSTEM_PROMPT]
    for d in extra_dirs or []:
        cmd += ["--add-dir", d]
    return cmd


def call_claude(prompt_text, cwd, model, claude_bin=None, timeout=None,
                extra_dirs=None, max_thinking_tokens=None):
    """``claude -p --output-format json`` を 1 回起動する。

    ``max_thinking_tokens`` を渡すと、子プロセスの環境変数
    ``MAX_THINKING_TOKENS`` にその値をセットする（0 なら思考を無効化、
    正の値ならその予算に制限する。既定 None は環境をいじらず claude の既定に任せる）。

    戻り値は常に dict（例外は投げない。失敗は ``ok=False`` で表す）:
    ``{"ok", "timedOut", "durationMs", "cmd", "text", "envelope", "costUsd",
      "usage", "isError", "sessionId", "error", "stdout", "stderr"}``
    """
    timeout = DEFAULT_TIMEOUT_SEC if timeout is None else timeout
    cmd = build_claude_cmd(model, claude_bin=claude_bin, extra_dirs=extra_dirs)
    env = None
    if max_thinking_tokens is not None:
        env = dict(os.environ)
        env[MAX_THINKING_TOKENS_ENV] = str(int(max_thinking_tokens))
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=cwd, input=prompt_text, env=env,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "timedOut": True,
                "error": "claude -p がタイムアウトしました (%ss)" % timeout,
                "durationMs": int((time.time() - t0) * 1000), "cmd": cmd}
    except OSError as exc:
        return {"ok": False, "timedOut": False,
                "error": "claude を起動できません: %s" % exc,
                "durationMs": int((time.time() - t0) * 1000), "cmd": cmd}
    duration_ms = int((time.time() - t0) * 1000)
    if proc.returncode != 0:
        return {"ok": False, "timedOut": False,
                "error": "claude が終了コード %d で終了しました: %s"
                         % (proc.returncode, (proc.stderr or "").strip()[-2000:]),
                "durationMs": duration_ms, "cmd": cmd,
                "stdout": proc.stdout, "stderr": proc.stderr}
    try:
        envelope = json.loads(proc.stdout)
    except ValueError as exc:
        return {"ok": False, "timedOut": False,
                "error": "claude の出力が JSON ではありません: %s" % exc,
                "durationMs": duration_ms, "cmd": cmd,
                "stdout": (proc.stdout or "")[-4000:], "stderr": proc.stderr}
    text = envelope.get("result") if isinstance(envelope, dict) else None
    return {
        "ok": True, "timedOut": False, "durationMs": duration_ms, "cmd": cmd,
        "envelope": envelope, "text": text,
        "costUsd": envelope.get("total_cost_usd") if isinstance(envelope, dict) else None,
        "usage": envelope.get("usage") if isinstance(envelope, dict) else None,
        "isError": envelope.get("is_error") if isinstance(envelope, dict) else None,
        "sessionId": envelope.get("session_id") if isinstance(envelope, dict) else None,
        "error": None,
    }


# --------------------------------------------------------------------------- テンプレート

_TEMPLATE_CACHE = {}


def load_template(name):
    tpl = _TEMPLATE_CACHE.get(name)
    if tpl is None:
        path = os.path.join(PROMPTS_DIR, name + ".md")
        with open(path, "r", encoding="utf-8") as f:
            tpl = string.Template(f.read())
        _TEMPLATE_CACHE[name] = tpl
    return tpl


#: プロンプトの版（``--prompt-version``）ごとのテンプレート名。v1 は据え置き、
#: v2（既定）で小節線をまたぐタイの判定材料（``boundary_ties_block``）と規則を追加した
#: （2026-09-19。docs/specs/review-ai.md §3.1）。
PROMPT_TEMPLATES = {
    "v1": {
        "verify": "notes-verify-v1",
        "transcribe": "notes-transcribe-v1",
        "recheck": "notes-recheck-v1",
    },
    "v2": {
        "verify": "notes-verify-v2",
        "transcribe": "notes-transcribe-v2",
        "recheck": "notes-recheck-v2",
    },
}
VALID_PROMPT_VERSIONS = tuple(PROMPT_TEMPLATES)
DEFAULT_PROMPT_VERSION = "v2"

#: 後方互換のためのエイリアス（v1 テンプレート名の辞書）。新しいコードは
#: ``PROMPT_TEMPLATES[prompt_version]`` を使うこと。
PROMPT_VERSION = PROMPT_TEMPLATES["v1"]


# --------------------------------------------------------------------------- Unit 組み立て

def attrs_line(attrs):
    attrs = attrs or {}
    parts = []
    t = attrs.get("time")
    if t:
        sym = attrs.get("timeSymbol")
        parts.append("time=%s%s" % (t, "[%s]" % sym if sym else ""))
    if attrs.get("key") is not None:
        parts.append("key=%s" % attrs["key"])
    if attrs.get("clef"):
        parts.append("clef=%s" % attrs["clef"])
    return " ".join(parts) if parts else "(不明)"


def tie_in_for_part(sc, pid, idx):
    """``idx`` に入るときにタイで続いている音のリスト ``[(voice, pitch, kind), ...]``。"""
    if idx <= 0 or idx - 1 >= sc.measure_count(pid):
        return []
    content = sc.cell_content(pid, idx - 1)
    out = []
    for v in sorted(content["voices"], key=voice_sort_key):
        evs = content["voices"][v]
        if not evs:
            continue
        last = max(evs, key=lambda e: parse_frac(e["onset"]))
        tie = last.get("tie") or {}
        for p, k in tie.items():
            if k in ("start", "stop+start"):
                out.append((v, p, k))
    return out


# --------------------------------------------------------------------------- 境界イベント（タイ判定用）

def edge_events_of_content(content, edge):
    """``content``（CellContent）の、全声部を通した最初/最後 onset のイベント。

    ``edge``: ``"first"`` または ``"last"``。戻り値は ``[(voice, event), ...]``
    （同 onset に複数声部/和音がある場合は全部含む）。空セルなら ``[]``。
    タイの突き合わせ（小節線をまたぐタイの自動対応付け、§4.1）とプロンプトの
    境界情報ブロック（§3.1 の ``boundary_ties_block``）の両方が使う。
    """
    events = []
    for v in sorted((content.get("voices") or {}), key=voice_sort_key):
        for e in content["voices"][v]:
            events.append((parse_frac(e["onset"]), v, e))
    if not events:
        return []
    events.sort(key=lambda t: (t[0], voice_sort_key(t[1])))
    target = events[-1][0] if edge == "last" else events[0][0]
    return [(v, e) for (o, v, e) in events if o == target]


def boundary_events_for_part(sc, pid, idx):
    """``idx`` の前小節の最後のイベント／次小節の最初のイベント（現状 XML）。

    戻り値 ``{"prevLast": [(voice, event), ...] か None, "nextFirst": 同左}``。
    前/次に小節が無ければ（ページ端・run の端）その側は ``None``。
    """
    prev = None
    if idx > 0:
        prev = edge_events_of_content(sc.cell_content(pid, idx - 1), "last")
    nxt = None
    if idx + 1 < sc.measure_count(pid):
        nxt = edge_events_of_content(sc.cell_content(pid, idx + 1), "first")
    return {"prevLast": prev, "nextFirst": nxt}


def _fmt_edge_events(events):
    """``[(voice, event), ...]`` -> ``"v1: Bb4(tieなし), Eb3(tie=start)"`` 形式。"""
    if events is None:
        return "(小節が存在しない)"
    if not events:
        return "(音符なし)"
    parts = []
    for v, e in events:
        pitches = e.get("pitches") or []
        if not pitches:
            parts.append("v%s: 休符" % v)
            continue
        tie = e.get("tie") or {}
        names = []
        for p in pitches:
            k = tie.get(p)
            names.append("%s(tie=%s)" % (p, k) if k else "%s(tieなし)" % p)
        parts.append("v%s: %s" % (v, "+".join(names)))
    return "; ".join(parts)


def _boundary_ties_block(unit, part_names):
    """プロンプト v2 の ``${boundary_ties_block}``: パートごとの前後境界の音。"""
    lines = []
    for pid in sorted(unit["parts"]):
        b = unit["parts"][pid].get("boundary") or {}
        prev_txt = _fmt_edge_events(b.get("prevLast"))
        next_txt = _fmt_edge_events(b.get("nextFirst"))
        lines.append("- %s (%s): 前小節の最後 = %s ／ 次小節の最初 = %s"
                     % (pid, part_names.get(pid, pid), prev_txt, next_txt))
    return "\n".join(lines) if lines else "(パートがありません)"


def _stack_record(cells_doc, idx):
    return (cells_doc.get("stacks") or {}).get(str(idx))


def _system_for(manifest, sheet_no, system_no):
    for s in manifest.get("systems") or []:
        if s.get("sheet") == sheet_no and s.get("system") == system_no:
            return s
    return None


def context_image_path(run_dir, manifest, sheet_no, system_no, cache_dir,
                       max_width=1400, magick_bin=None):
    """段のコンテキスト画像（大きければ縮小したコピー）の run_dir 相対パスを返す。

    ``crops/ai/system-*.png`` をそのまま使うと大きすぎる場合があるので、
    ``max_width`` を超えるときだけ ``cache_dir`` に縮小コピーを作る（キャッシュする）。
    """
    sysinfo = _system_for(manifest, sheet_no, system_no)
    if sysinfo is None:
        return None
    src_rel = (sysinfo.get("crops") or {}).get("ai")
    if not src_rel:
        return None
    src_abs = os.path.join(run_dir, src_rel)
    ident = subprocess.run([magick_bin or guides_mod.MAGICK_BIN, "identify",
                            "-format", "%w", src_abs],
                           capture_output=True, text=True)
    try:
        width = int((ident.stdout or "0").split()[0])
    except (ValueError, IndexError):
        width = 0
    if width <= max_width:
        return src_rel
    out_name = "system-%d-%d.png" % (sheet_no, system_no)
    out_path = os.path.join(cache_dir, out_name)
    if not os.path.exists(out_path) or \
            os.path.getmtime(out_path) < os.path.getmtime(src_abs):
        os.makedirs(cache_dir, exist_ok=True)
        subprocess.run([magick_bin or guides_mod.MAGICK_BIN, src_abs,
                        "-filter", "Lanczos", "-resize", "%dx" % max_width,
                        out_path], check=True, capture_output=True)
    return os.path.relpath(out_path, run_dir)


class AiContext(object):
    """1 回の ``run`` 実行に必要な状態をまとめたもの。"""

    def __init__(self, run_dir, tag, mode="verify", model=DEFAULT_MODEL,
                guides=False, claude_bin=None, timeout=None, limit_calls=None,
                jobs=1, magick_bin=None, max_thinking_tokens=None,
                prompt_version=None, tie_pairing=True):
        self.run_dir = run_dir
        self.tag = tag
        self.mode = mode
        self.model = model
        self.guides = bool(guides)
        self.claude_bin = claude_bin
        self.timeout = timeout
        self.limit_calls = limit_calls
        self.jobs = max(1, int(jobs or 1))
        self.magick_bin = magick_bin
        self.max_thinking_tokens = max_thinking_tokens
        self.prompt_version = prompt_version or DEFAULT_PROMPT_VERSION
        #: resynth 時に小節線をまたぐタイの自動対応付け（§4.1）を行うかどうか。raw
        #: ファイルの内容やキャッシュ署名には影響しない（生成後の後処理なので）ため、
        #: tag_config_of()/_ensure_tag_config_matches() の対象には含めない——同じ tag を
        #: 「突き合わせあり/なし」で resynth し直せる（--no-tie-pairing はいつでも切替可）。
        self.tie_pairing = bool(tie_pairing)
        self.manifest = load_manifest(run_dir)
        self.part_names = manifest_part_names(self.manifest)
        self.part_ids = [p["id"] for p in self.manifest.get("parts") or []] \
            or sorted(self.part_names)
        self.cells_doc = _read_json(os.path.join(run_dir, "cells.json"), {"cells": {}, "stacks": {}})
        self.xml_path = self._resolve_xml()
        self.sc = Score.load(self.xml_path)
        self.tag_dir = os.path.join(run_dir, "phase2", "ai-runs", tag)
        self.raw_dir = os.path.join(self.tag_dir, "raw")
        self.context_dir = os.path.join(self.tag_dir, "context")
        self._call_count = 0
        self._call_lock = threading.Lock()

    def _resolve_xml(self):
        base = os.path.join(self.run_dir, "phase2", "base.musicxml")
        if os.path.exists(base):
            return base
        rel = (self.manifest.get("source") or {}).get("musicxml")
        if not rel:
            raise AiError("manifest に source.musicxml がありません")
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        for root in (repo_root, os.getcwd(), self.run_dir):
            cand = os.path.join(root, rel)
            if os.path.exists(cand):
                return cand
        raise AiError("MusicXML が見つかりません: %s" % rel)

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


def build_stack_unit(ctx, idx):
    """1 idx 分の Unit（画像パス・現状 CellContent・タイ・attributes）。CAUTIONARY
    スタック（段末の予告記号。小節ではないので本来 idx を持たないはずだが念のため
    フィルタする）や存在しない idx は None。

    ``PICKUP``（弱起）は本物の小節なので**除外しない**——かつて ``stack.get("special")``
    の真偽だけで判定していたため、``special="PICKUP"`` の idx 0 も CAUTIONARY と
    同様に skip されてしまい、``--idx 0-...`` を指定しても idx 0 が一度も AI に
    渡らないバグだった（2026-09-19 発見・修正。docs/specs/review-ai.md §8）。
    """
    stack = _stack_record(ctx.cells_doc, idx)
    if stack is None or stack.get("special") == "CAUTIONARY":
        return None
    parts = {}
    for pid in ctx.part_ids:
        if idx >= ctx.sc.measure_count(pid):
            continue
        cell = (ctx.cells_doc.get("cells") or {}).get("%s:%d" % (pid, idx))
        content = ctx.sc.cell_content(pid, idx)
        cell_hash = ctx.sc.cell_hash(pid, idx)
        crop_ai = (cell or {}).get("crops", {}).get("ai")
        crop_guides = None
        if ctx.guides:
            try:
                res = guides_mod.render_cell_guides(
                    ctx.run_dir, ctx.manifest, ctx.cells_doc, ctx.sc, idx, pid,
                    magick_bin=ctx.magick_bin)
                crop_guides = res["path"]
            except guides_mod.GuideError:
                crop_guides = None
        parts[pid] = {
            "content": content,
            "hash": cell_hash,
            "cropAi": crop_ai,
            "cropGuides": crop_guides,
            "tieIn": tie_in_for_part(ctx.sc, pid, idx),
            "boundary": boundary_events_for_part(ctx.sc, pid, idx),
        }
    if not parts:
        return None
    sheet_no = stack.get("sheet")
    system_no = stack.get("system")
    ctx_img = None
    if sheet_no and system_no:
        ctx_img = context_image_path(ctx.run_dir, ctx.manifest, sheet_no, system_no,
                                     ctx.context_dir, magick_bin=ctx.magick_bin)
    return {
        "idx": idx, "stackImage": (stack.get("crops") or {}).get("ai"),
        "contextImage": ctx_img, "parts": parts,
    }


# --------------------------------------------------------------------------- プロンプト組み立て

def _part_images_block(unit, part_names):
    lines = []
    for pid in sorted(unit["parts"]):
        info = unit["parts"][pid]
        path = info["cropGuides"] or info["cropAi"]
        lines.append("     - %s (%s): %s" % (pid, part_names.get(pid, pid), path))
    return "\n".join(lines)


def _parts_current_block(unit, part_names):
    lines = []
    for pid in sorted(unit["parts"]):
        info = unit["parts"][pid]
        content = info["content"]
        lines.append("### %s (%s)  %s" % (pid, part_names.get(pid, pid),
                                          attrs_line(content["attributes"])))
        text_lines = evtext.voices_to_lines(content["voices"])
        if text_lines:
            lines.append("\n".join("    " + t for t in text_lines))
        else:
            lines.append("    (音符なし)")
    return "\n".join(lines)


def _tie_in_block(unit, part_names):
    rows = []
    for pid in sorted(unit["parts"]):
        for v, p, k in unit["parts"][pid]["tieIn"]:
            rows.append("- %s voice%s: %s (%s)" % (pid, v, p, k))
    return "\n".join(rows) if rows else "(タイで続く音はありません)"


def render_stack_prompt(unit, mode, part_names, prompt_version=None):
    prompt_version = prompt_version or DEFAULT_PROMPT_VERSION
    templates = PROMPT_TEMPLATES[prompt_version]
    tpl_name = "verify" if mode == "verify" else "transcribe"
    tpl = load_template(templates[tpl_name])
    subst = {
        "idx": str(unit["idx"]),
        "stack_image": unit["stackImage"] or "(なし)",
        "context_image": unit["contextImage"] or "(なし)",
        "part_images_block": _part_images_block(unit, part_names),
        "parts_current_block": _parts_current_block(unit, part_names),
        "tie_in_block": _tie_in_block(unit, part_names),
        "boundary_ties_block": _boundary_ties_block(unit, part_names),
        "event_format_help": EVENT_FORMAT_HELP,
    }
    prompt = tpl.safe_substitute(subst)
    images = [unit["stackImage"], unit["contextImage"]]
    for pid in sorted(unit["parts"]):
        info = unit["parts"][pid]
        images.append(info["cropGuides"] if info["cropGuides"] else info["cropAi"])
    images = [p for p in images if p]
    return prompt, templates[tpl_name], images


def render_recheck_prompt(unit, part_id, current_text, transcribed_text,
                          guides_image, part_names, prompt_version=None):
    prompt_version = prompt_version or DEFAULT_PROMPT_VERSION
    templates = PROMPT_TEMPLATES[prompt_version]
    tpl = load_template(templates["recheck"])
    info = unit["parts"][part_id]
    subst = {
        "idx": str(unit["idx"]), "part_id": part_id,
        "part_name": part_names.get(part_id, part_id),
        "attrs_line": attrs_line(info["content"]["attributes"]),
        "guides_image": guides_image or info["cropAi"],
        "stack_image": unit["stackImage"] or "(なし)",
        "current_text": current_text or "(なし)",
        "transcribed_text": transcribed_text or "(なし)",
        "tie_in_block": _tie_in_block(unit, part_names),
        "boundary_ties_block": _boundary_ties_block(unit, part_names),
        "event_format_help": EVENT_FORMAT_HELP,
    }
    prompt = tpl.safe_substitute(subst)
    images = [guides_image or info["cropAi"], unit["stackImage"]]
    images = [p for p in images if p]
    return prompt, templates["recheck"], images


# --------------------------------------------------------------------------- 出力の検証

def validate_ai_part(part_obj, time_str):
    """AI が返した 1 パート分の dict を検証する。``(voices, hard_errors, warnings)``。

    ``verdict != "wrong"`` かつ ``events`` が無ければ ``voices={}`` で hard_errors 無し。
    """
    verdict = part_obj.get("verdict")
    events = part_obj.get("events")
    if not events:
        if verdict == "wrong":
            return {}, ["verdict=wrong なのに events がありません"], []
        return {}, [], []
    text = "\n".join(str(e) for e in events)
    voices, parse_errors = evtext.parse_events_text(text)
    hard, warnings = evtext.validate_voices(voices, time_str)
    return voices, parse_errors + hard, warnings


def validate_ai_result(obj, unit):
    """AI の JSON 全体を検証する。``{part_id: (voices, hard_errors, warnings)}``。"""
    out = {}
    parts_obj = obj.get("parts") if isinstance(obj, dict) else None
    if not isinstance(parts_obj, dict):
        for pid in unit["parts"]:
            out[pid] = ({}, ["JSON に 'parts' がありません"], [])
        return out
    for pid in unit["parts"]:
        p = parts_obj.get(pid)
        if not isinstance(p, dict):
            out[pid] = ({}, ["このパートの結果が JSON にありません"], [])
            continue
        if p.get("verdict") not in VALID_VERDICTS:
            out[pid] = ({}, ["verdict が不正: %r" % (p.get("verdict"),)], [])
            continue
        time_str = unit["parts"][pid]["content"]["attributes"].get("time")
        out[pid] = validate_ai_part(p, time_str)
    return out


# --------------------------------------------------------------------------- キャッシュ

def _cell_hashes(unit):
    return dict((pid, info["hash"]) for pid, info in unit["parts"].items())


def _signature(unit, mode, model, guides, prompt_version, max_thinking_tokens=None):
    return {"mode": mode, "model": model, "guides": bool(guides),
            "promptVersion": prompt_version, "cellHashes": _cell_hashes(unit),
            "maxThinkingTokens": max_thinking_tokens}


def _attempts_ever_succeeded(data):
    """``attempts`` のどれかが ``claude`` の呼び出し自体には成功した（=タイムアウトや
    起動失敗ではない）かどうか。全滅なら「一度も本当には試せていない」とみなし、
    キャッシュとして使わない（中断再開は「読めたが解析に失敗した」ケースのためのもので、
    タイムアウト等で一度も応答を得られなかった呼び出しを永久にキャッシュしないため）。"""
    for a in data.get("attempts") or []:
        if a.get("ok"):
            return True
    return False


def _cached_raw(raw_path, signature):
    data = _read_json(raw_path)
    if data is None:
        return None
    sig2 = {"mode": data.get("mode"), "model": data.get("model"),
            "guides": data.get("guides"), "promptVersion": data.get("promptVersion"),
            "cellHashes": data.get("cellHashes"),
            "maxThinkingTokens": data.get("maxThinkingTokens")}
    if sig2 != signature:
        return None
    if not _attempts_ever_succeeded(data):
        return None
    return data


# --------------------------------------------------------------------------- 1 スタックの実行

def _attempt(ctx, prompt_text, extra_dirs=None):
    ctx.note_call()
    return call_claude(prompt_text, cwd=ctx.run_dir, model=ctx.model,
                       claude_bin=ctx.claude_bin, timeout=ctx.timeout,
                       extra_dirs=extra_dirs,
                       max_thinking_tokens=ctx.max_thinking_tokens)


def _run_prompt_with_retry(ctx, unit, prompt_text, prompt_version):
    """1 回呼び出し、パース/整合性エラーがあれば 1 回だけ再試行する。

    戻り値: ``(final_parts_dict, attempts_list)``。``final_parts_dict`` は
    ``{pid: {"verdict","confidence","reason","voices","structureSuspect","raw"}}``。
    """
    attempts = []
    attempt1 = _attempt(ctx, prompt_text)
    attempts.append(attempt1)
    parsed = None
    parse_error = None
    if attempt1["ok"]:
        try:
            parsed = extract_json_object(attempt1["text"] or "")
        except ValueError as exc:
            parse_error = str(exc)
    else:
        parse_error = attempt1.get("error")

    validated = validate_ai_result(parsed, unit) if parsed is not None else None
    needs_retry = parsed is None or any(errs for _v, errs, _w in validated.values())

    if needs_retry:
        problems = []
        if parse_error:
            problems.append("前回の呼び出しに失敗しました: %s" % parse_error)
        if validated:
            for pid, (_v, errs, _w) in validated.items():
                if errs:
                    problems.append("%s: %s" % (pid, "; ".join(errs)))
        retry_prompt = (prompt_text
                        + "\n\n---\n前回の出力に問題がありました。以下を直して、"
                          "もう一度、指示どおり JSON 1個だけを出力してください:\n"
                        + "\n".join("- %s" % p for p in problems))
        attempt2 = _attempt(ctx, retry_prompt)
        attempts.append(attempt2)
        if attempt2["ok"]:
            try:
                parsed2 = extract_json_object(attempt2["text"] or "")
                validated2 = validate_ai_result(parsed2, unit)
                # 再試行後も壊れているパートだけ古い結果を捨てて unreadable にする
                parsed = parsed2
                validated = validated2
                parse_error = None
            except ValueError as exc:
                parse_error = "再試行後も解析できません: %s" % exc
        else:
            parse_error = "再試行も失敗しました: %s" % attempt2.get("error")

    final = {}
    parts_obj = (parsed or {}).get("parts") if isinstance(parsed, dict) else {}
    if not isinstance(parts_obj, dict):
        parts_obj = {}
    fallback_reason = parse_error or "結果がありません"
    for pid in unit["parts"]:
        p = parts_obj.get(pid) if isinstance(parts_obj.get(pid), dict) else {}
        voices, errs, warnings = (validated or {}).get(pid, ({}, [fallback_reason], []))
        if errs:
            final[pid] = {"verdict": "unreadable", "confidence": 0.0,
                          "reason": "解析/検証に失敗: %s" % "; ".join(errs),
                          "voices": {}, "structureSuspect": bool(p.get("structureSuspect")),
                          "warnings": warnings, "raw": p}
        else:
            final[pid] = {"verdict": p.get("verdict", "unreadable"),
                          "confidence": p.get("confidence"), "reason": p.get("reason"),
                          "voices": voices, "structureSuspect": bool(p.get("structureSuspect")),
                          "warnings": warnings, "raw": p}
    return final, attempts


def run_stack(ctx, idx, unit=None):
    """1 idx のスタックを実行する（キャッシュ・検証・再試行込み）。raw ファイルを書く。"""
    unit = unit or build_stack_unit(ctx, idx)
    if unit is None:
        return {"idx": idx, "skipped": True, "reason": "special stack or no cells"}

    prompt_text, prompt_version, images = render_stack_prompt(
        unit, ctx.mode, ctx.part_names, prompt_version=ctx.prompt_version)
    signature = _signature(unit, ctx.mode, ctx.model, ctx.guides, prompt_version,
                           ctx.max_thinking_tokens)
    raw_path = os.path.join(ctx.raw_dir, "stack-%04d.json" % idx)

    cached = _cached_raw(raw_path, signature)
    if cached is not None:
        return {"idx": idx, "cached": True, "final": cached["final"],
                "durationMsTotal": 0, "costUsdTotal": 0.0, "callCount": 0,
                "raw": cached}

    t0 = time.time()
    final, attempts = _run_prompt_with_retry(ctx, unit, prompt_text, prompt_version)
    duration_total = int((time.time() - t0) * 1000)
    cost_total = sum(a.get("costUsd") or 0.0 for a in attempts if a.get("ok"))

    raw_doc = {
        "idx": idx, "mode": ctx.mode, "model": ctx.model, "guides": ctx.guides,
        "maxThinkingTokens": ctx.max_thinking_tokens,
        "promptVersion": prompt_version, "cellHashes": _cell_hashes(unit),
        "prompt": prompt_text, "images": images,
        "attempts": [_strip_attempt(a) for a in attempts],
        "final": final, "durationMsTotal": duration_total,
        "costUsdTotal": cost_total, "callCount": len(attempts),
    }
    _write_json_atomic(raw_path, raw_doc)
    return {"idx": idx, "cached": False, "final": final,
            "durationMsTotal": duration_total, "costUsdTotal": cost_total,
            "callCount": len(attempts), "raw": raw_doc}


def _strip_attempt(a):
    """raw 保存用に整形する（現状はそのまま複製するだけ。``call_claude`` が失敗時の
    ``stdout``/``stderr`` を既に切り詰めているので、ここでの追加のトリミングは不要）。"""
    return dict(a)


# --------------------------------------------------------------------------- マーク合成

class MarkIdAllocator(object):
    def __init__(self):
        self._n = {}

    def next(self, idx, part_id):
        key = (idx, part_id)
        n = self._n.get(key, 0) + 1
        self._n[key] = n
        return "p2-%04d-%s-a%d" % (idx, part_id, n)


def _load_rule_marks_by_cell(run_dir):
    """現在の ``phase2/marks.json`` を読み、``{"P3:7": [mark, ...]}`` の索引を作る（読むだけ）。"""
    path = os.path.join(run_dir, "phase2", "marks.json")
    doc = _read_json(path, {"marks": []})
    marks = doc.get("marks") if isinstance(doc, dict) else doc
    by_cell = {}
    for m in marks or []:
        sc = m.get("scope") or {}
        for pid in sc.get("parts") or []:
            for i in range(sc.get("from", 0), sc.get("to", sc.get("from", 0)) + 1):
                by_cell.setdefault("%s:%d" % (pid, i), []).append(m)
    return by_cell


def synthesize_marks(ctx, idx, unit, final_parts, allocator, rule_by_cell,
                     evidence_extra=None, always_diff_parts=None):
    """1 idx のマーク合成。``(marks, disagreements)``。

    ``always_diff_parts``: このセルで「現在の XML を見ずに書き起こした」読み取り
    （``transcribe`` モード単独、または ``twopass`` の 1 パス目でその後 recheck
    されなかったパート）の part id 集合。これらのパートは ``verdict`` に関係なく
    （transcribe の `verdict="ok"` は「（画像を）読み取れた」の意味でしかなく、
    「現状の XML と一致する」という意味ではないため）、``events``（voices）を必ず
    現状の CellContent と比較する。``verify``/``recheck`` 由来のパート（このセット
    に含まれない）は従来どおり ``verdict=="wrong"`` のときだけ比較する
    （2026-09-19 発見・修正のバグ: 以前は常に verify 流の判定をしていたため、
    transcribe モードは 12/12 スタックとも 0 マークになっていた。
    docs/specs/review-ai.md §8）。
    """
    always_diff_parts = always_diff_parts or set()
    marks = []
    disagreements = []
    for pid in sorted(unit["parts"]):
        info = unit["parts"][pid]
        ai = final_parts.get(pid)
        if ai is None:
            continue
        cell_key = "%s:%d" % (pid, idx)
        rule_marks_here = [m for m in rule_by_cell.get(cell_key, [])
                           if m.get("source") == "rule"]

        base_evidence = {"model": ctx.model, "mode": ctx.mode,
                         "guides": ctx.guides,
                         "promptVersion": _expected_prompt_version(
                             ctx.mode, ctx.prompt_version),
                         "maxThinkingTokens": ctx.max_thinking_tokens,
                         "crop": info["cropGuides"] or info["cropAi"]}
        if evidence_extra:
            base_evidence.update(evidence_extra)

        if ai["verdict"] == "unreadable":
            m = _make_mark(allocator, idx, pid, "other", ai.get("confidence") or 0.0,
                           ai.get("reason") or "AI が判読不能と回答しました",
                           dict(base_evidence), None,
                           source="ai", base_hash={cell_key: info["hash"]})
            marks.append(m)
            continue

        if ai.get("structureSuspect"):
            src = "ai+rule" if rule_marks_here else "ai"
            ev = dict(base_evidence)
            if rule_marks_here:
                ev["absorbedRuleMarks"] = [rm.get("id") for rm in rule_marks_here]
            m = _make_mark(allocator, idx, pid, "structure-suspect",
                           ai.get("confidence") or 0.5,
                           ai.get("reason") or "拍子/調号/音部記号を疑っています",
                           ev, None, source=src,
                           base_hash={cell_key: info["hash"]})
            marks.append(m)

        compare_regardless_of_verdict = pid in always_diff_parts
        if ai["voices"] and (ai["verdict"] == "wrong" or compare_regardless_of_verdict):
            # verdict=wrong は「そのセルの正しいイベント列を全部」書く契約なので、
            # AI の voices をそのまま新しい CellContent として使う。transcribe 系
            # （compare_regardless_of_verdict）も同様に「書き起こした内容が全部」。
            new_content = evtext.voices_to_content(
                info["content"]["attributes"], info["content"]["midAttributes"],
                ai["voices"])
        else:
            # verdict=ok（events 省略可）や、wrong なのに events が空（検証で弾かれず
            # ここまで来た防御的なケース）は「現状のままで良い」とみなす。
            new_content = info["content"]
        diff = evtext.diff_cell_content(info["content"], new_content)
        if not diff:
            if rule_marks_here:
                for rm in rule_marks_here:
                    disagreements.append({"ruleMarkId": rm.get("id"), "part": pid,
                                          "idx": idx,
                                          "aiReason": ai.get("reason") or ""})
            continue

        category = _category_from_diff(diff)
        src = "ai+rule" if rule_marks_here else "ai"
        proposal = {"measures": {pid: [new_content]}}
        ev = dict(base_evidence)
        if rule_marks_here:
            ev["absorbedRuleMarks"] = [rm.get("id") for rm in rule_marks_here]
        m = _make_mark(allocator, idx, pid, category, ai.get("confidence") or 0.5,
                       ai.get("reason") or "画像と食い違うと判定されました",
                       ev, proposal, source=src,
                       base_hash={cell_key: info["hash"]})
        marks.append(m)
    return marks, disagreements


def _category_from_diff(diff):
    cats = []
    for changes in diff.values():
        for ch in changes:
            cats.append(ch["category"])
    if not cats:
        return "other"
    uniq = set(cats)
    if len(uniq) == 1:
        return next(iter(uniq))
    # 最頻値。同数なら仕様の語彙順で先にあるものを優先する。
    order = ["pitch", "accidental", "duration", "dot", "tie", "tuplet",
            "note-missing", "note-extra", "rest", "other"]
    counts = {}
    for c in cats:
        counts[c] = counts.get(c, 0) + 1
    best = max(counts.items(), key=lambda kv: (kv[1], -order.index(kv[0])
              if kv[0] in order else 0))
    return best[0]


def _make_mark(allocator, idx, part_id, category, confidence, reason,
              evidence, proposal, source, base_hash):
    return {
        "id": allocator.next(idx, part_id),
        "phase": "notes",
        "scope": {"parts": [part_id], "from": idx, "to": idx},
        "baseHash": base_hash,
        "source": source,
        "category": category,
        "confidence": round(float(confidence), 3) if confidence is not None else None,
        "reason": reason,
        "evidence": evidence,
        "proposal": proposal,
        "supersedes": None,
    }


# --------------------------------------------------------------------------- 小節線をまたぐタイの自動対応付け

#: 突き合わせで新規マークを作るときの既定確信度（隣に「借りられる」マークが無いとき）。
#: 機械的な整合づけなので高めに置く。
AUTO_TIE_DEFAULT_CONFIDENCE = 0.9


def _mark_index_by_single_cell(marks, sources=("ai", "ai+rule")):
    """``{(part_id, idx): mark}``。単一セル（``from==to``・``parts`` が 1 個）の
    ``sources``（既定 ``ai``/``ai+rule``）に該当するマークで、そのパートに提案が
    あるものだけを索引する（タイの突き合わせが「今のところこのセルで有効な提案」を
    引くための索引）。``repropose``（M3、ヒント付き再提案）は ``"hint"`` も含めて
    呼ぶ——新しく作った hint マーク自身も「そのセルの今の提案」として扱うため。"""
    out = {}
    for m in marks:
        if m.get("source") not in sources:
            continue
        sc = m.get("scope") or {}
        parts = sc.get("parts") or []
        lo = sc.get("from")
        hi = sc.get("to", lo)
        if lo is None or lo != hi or len(parts) != 1:
            continue
        pid = parts[0]
        contents = ((m.get("proposal") or {}).get("measures") or {}).get(pid)
        if not contents or len(contents) != 1:
            continue
        out[(pid, lo)] = m
    return out


def _content_for_cell(by_cell, unit_by_idx, pid, idx):
    """(pid, idx) の「今のところの有効内容」。ai/ai+rule 提案があればその
    CellContent、無ければベースの現状内容。"""
    mark = by_cell.get((pid, idx))
    if mark is not None:
        return mark["proposal"]["measures"][pid][0]
    return unit_by_idx[idx]["parts"][pid]["content"]


def _edge_pitch_ties(content, edge):
    """``content`` の指定端（'first'/'last'）にある音名 -> tie 種別（無ければ None）。"""
    out = {}
    for _v, e in edge_events_of_content(content, edge):
        tie = e.get("tie") or {}
        for p in e.get("pitches") or []:
            out[p] = tie.get(p)
    return out


def _apply_tie_patches(content, edge, patches):
    """``content`` の複製に、指定端のイベントのうち対象音名を含むものへ
    ``tie[pitch] = kind`` をまとめて適用して返す（``patches``: ``{pitch: kind}``）。"""
    content = copy.deepcopy(content)
    for _v, e in edge_events_of_content(content, edge):
        pitches = e.get("pitches") or []
        for pitch, kind in patches.items():
            if pitch in pitches:
                e.setdefault("tie", {})[pitch] = kind
    return content


def pair_boundary_ties(marks, unit_by_idx, allocator, sources=("ai", "ai+rule")):
    """小節線をまたぐタイを自動で対にする（review-ai.md §4.1）。

    ``unit_by_idx`` に両方の idx が揃っている隣接セル（idx, idx+1）だけを対象に、
    前セル最後のイベントと次セル最初のイベントで同じ音名が両方にあり、
    片側にしか tie（前セル側=start 系、次セル側=stop 系）が無ければ、
    無い側にそれを足す提案を作る（**双方向**: 前セルに start があって次セルに
    stop が無ければ次セル側を補い、逆に次セルに stop があって前セルに start が
    無ければ前セル側を補う）。既存の ai/ai+rule マークがあればその提案を書き換え、
    無ければ ``source:"ai", category:"tie"`` の新規マークを作る
    （``evidence.autoTiePair: true``）。両側とも tie が無い場合（単なる同音の
    打ち直しかもしれない）には何もしない。

    対象は ``unit_by_idx`` に両方の idx がある隣接セルだけ（＝この resynth が
    実際に処理した idx の範囲内。範囲外の隣接小節までは遡らない——仕様上「同じ run
    の中でユニットが存在する隣接セルだけでよい」という簡略化）。

    ``sources``: どの ``source`` を「そのセルの既存提案」とみなすか（既定
    ``ai``/``ai+rule``。``repropose`` は自分が今作った ``hint`` マークも含めて呼ぶ）。

    戻り値: 新規作成または変更したマークの id のリスト。
    """
    by_cell = _mark_index_by_single_cell(marks, sources=sources)
    touched = []
    for idx in sorted(unit_by_idx):
        nxt = idx + 1
        if nxt not in unit_by_idx:
            continue
        unit_a, unit_b = unit_by_idx[idx], unit_by_idx[nxt]
        for pid in sorted(set(unit_a["parts"]) & set(unit_b["parts"])):
            content_a = _content_for_cell(by_cell, unit_by_idx, pid, idx)
            content_b = _content_for_cell(by_cell, unit_by_idx, pid, nxt)
            last_ties = _edge_pitch_ties(content_a, "last")
            first_ties = _edge_pitch_ties(content_b, "first")
            patch_a, patch_b = {}, {}
            for pitch in sorted(set(last_ties) & set(first_ties)):
                dep, arr = last_ties[pitch], first_ties[pitch]
                dep_has_start = dep in ("start", "stop+start")
                arr_has_stop = arr in ("stop", "stop+start")
                if dep_has_start and not arr_has_stop:
                    patch_b[pitch] = "stop+start" if arr == "start" else "stop"
                elif arr_has_stop and not dep_has_start:
                    patch_a[pitch] = "stop+start" if dep == "stop" else "start"
            if patch_b:
                new_content = _apply_tie_patches(content_b, "first", patch_b)
                mark_id = _upsert_auto_tie_mark(
                    marks, by_cell, allocator, pid, nxt, new_content,
                    hash_source=unit_b, reason=("前小節 (idx %d) からのタイを受ける"
                                                "（自動で対にした）" % idx),
                    confidence_hint=by_cell.get((pid, idx)))
                touched.append(mark_id)
            if patch_a:
                new_content = _apply_tie_patches(content_a, "last", patch_a)
                mark_id = _upsert_auto_tie_mark(
                    marks, by_cell, allocator, pid, idx, new_content,
                    hash_source=unit_a, reason=("次小節 (idx %d) へ続くタイに合わせて"
                                                "開始を補った（自動で対にした）" % nxt),
                    confidence_hint=by_cell.get((pid, nxt)))
                touched.append(mark_id)
    return touched


def _upsert_auto_tie_mark(marks, by_cell, allocator, pid, idx, new_content,
                          hash_source, reason, confidence_hint):
    """(pid, idx) の既存 ai/ai+rule マークがあれば提案を差し替え、無ければ新規に
    ``source:"ai", category:"tie"`` のマークを作って ``marks``/``by_cell`` に足す。
    どちらでも ``evidence.autoTiePair = True`` を付ける。マーク id を返す。"""
    existing = by_cell.get((pid, idx))
    if existing is not None:
        existing["proposal"]["measures"][pid] = [new_content]
        existing.setdefault("evidence", {})["autoTiePair"] = True
        existing["reason"] = (existing.get("reason") or "") + "（%s）" % reason
        return existing["id"]

    confidence = (confidence_hint.get("confidence") if confidence_hint is not None
                 else None)
    if confidence is None:
        confidence = AUTO_TIE_DEFAULT_CONFIDENCE
    info = hash_source["parts"][pid]
    m = _make_mark(allocator, idx, pid, "tie", confidence, reason,
                   {"autoTiePair": True}, {"measures": {pid: [new_content]}},
                   source="ai", base_hash={"%s:%d" % (pid, idx): info["hash"]})
    marks.append(m)
    by_cell[(pid, idx)] = m
    return m["id"]


# --------------------------------------------------------------------------- twopass

def run_twopass_stack(ctx, idx, allocator, rule_by_cell):
    unit = build_stack_unit(ctx, idx)
    if unit is None:
        return {"idx": idx, "skipped": True}, [], []

    transcribe_ctx_mode = ctx.mode
    ctx.mode = "transcribe"
    try:
        pass1 = run_stack(ctx, idx, unit=unit)
    finally:
        ctx.mode = transcribe_ctx_mode
    final1 = pass1["final"]

    mismatched = []
    for pid, info in unit["parts"].items():
        ai = final1.get(pid) or {}
        if ai.get("verdict") == "unreadable":
            mismatched.append(pid)
            continue
        new_content = evtext.voices_to_content(
            info["content"]["attributes"], info["content"]["midAttributes"],
            ai.get("voices") or {})
        if evtext.diff_cell_content(info["content"], new_content):
            mismatched.append(pid)

    final2 = dict(final1)
    recheck_raws = []
    for pid in mismatched:
        info = unit["parts"][pid]
        current_text = "\n".join(evtext.voices_to_lines(info["content"]["voices"])) or "(なし)"
        ai1 = final1.get(pid) or {}
        transcribed_text = "\n".join(evtext.voices_to_lines(ai1.get("voices") or {})) or "(なし)"
        guides_path = info["cropGuides"]
        if not guides_path and ctx.guides is False:
            try:
                res = guides_mod.render_cell_guides(
                    ctx.run_dir, ctx.manifest, ctx.cells_doc, ctx.sc, idx, pid,
                    magick_bin=ctx.magick_bin)
                guides_path = res["path"]
            except guides_mod.GuideError:
                guides_path = None
        prompt, prompt_version, images = render_recheck_prompt(
            unit, pid, current_text, transcribed_text, guides_path, ctx.part_names,
            prompt_version=ctx.prompt_version)
        signature = {"mode": "recheck", "model": ctx.model, "guides": True,
                    "promptVersion": prompt_version,
                    "cellHashes": {pid: info["hash"]},
                    "maxThinkingTokens": ctx.max_thinking_tokens}
        raw_path = os.path.join(ctx.raw_dir, "cell-%04d-%s-recheck.json" % (idx, pid))
        cached = _cached_raw(raw_path, signature)
        if cached is not None:
            final2[pid] = cached["final"][pid]
            recheck_raws.append(cached)
            continue
        mini_unit = {"idx": idx, "parts": {pid: info}}
        t0 = time.time()
        final_r, attempts = _run_prompt_with_retry(ctx, mini_unit, prompt, prompt_version)
        raw_doc = {
            "idx": idx, "part": pid, "mode": "recheck", "model": ctx.model,
            "guides": True, "maxThinkingTokens": ctx.max_thinking_tokens,
            "promptVersion": prompt_version,
            "cellHashes": {pid: info["hash"]}, "prompt": prompt, "images": images,
            "attempts": [_strip_attempt(a) for a in attempts], "final": final_r,
            "durationMsTotal": int((time.time() - t0) * 1000),
            "costUsdTotal": sum(a.get("costUsd") or 0.0 for a in attempts if a.get("ok")),
            "callCount": len(attempts),
        }
        _write_json_atomic(raw_path, raw_doc)
        recheck_raws.append(raw_doc)
        final2[pid] = final_r.get(pid, final1.get(pid))

    # mismatched だったパートは recheck（verify 流の verdict）で上書き済み。それ以外は
    # 1 パス目（transcribe）の生の結果のままなので、verdict に関係なく比較する
    # （always_diff_parts）。mismatched=[] だった部分は「1 パス目の書き起こしが現状と
    # 一致した」ことが既に分かっている（diff 済み）ので、ここで通しても結果は変わらない。
    always_diff_parts = set(unit["parts"]) - set(mismatched)
    marks, disagreements = synthesize_marks(
        ctx, idx, unit, final2, allocator, rule_by_cell,
        evidence_extra={"twopassMismatched": mismatched},
        always_diff_parts=always_diff_parts)
    duration_total = (pass1.get("durationMsTotal") or 0) + \
        sum(r.get("durationMsTotal") or 0 for r in recheck_raws)
    cost_total = (pass1.get("costUsdTotal") or 0.0) + \
        sum(r.get("costUsdTotal") or 0.0 for r in recheck_raws)
    return {"idx": idx, "pass1": pass1, "recheck": recheck_raws,
            "mismatched": mismatched, "final": final2,
            "durationMsTotal": duration_total, "costUsdTotal": cost_total,
            "cached": pass1.get("cached", False) and not mismatched,
            }, marks, disagreements


# --------------------------------------------------------------------------- tag 設定の一貫性

def _expected_stack_mode(mode):
    """スタック単位の raw（``stack-XXXX.json``）に記録される ``mode``。

    ``twopass`` は 1 パス目に transcribe テンプレートを使うため（``run_twopass_stack`` が
    一時的に ``ctx.mode = "transcribe"`` にしてから ``run_stack`` を呼ぶ）、raw 上は
    常に ``"transcribe"`` になる。twopass かどうかは recheck raw の有無で判別する。
    """
    return "transcribe" if mode in ("transcribe", "twopass") else mode


def _expected_prompt_version(mode, prompt_version=None):
    """``mode``（と ``--prompt-version``、既定 ``DEFAULT_PROMPT_VERSION``）から、
    raw に残るはずのテンプレート名（例 ``"notes-verify-v2"``）を返す。この文字列
    そのものが版の識別子としてキャッシュ署名・meta・混在チェックに使われる
    （v1/v2 でファイル名が違うので、版が変われば自動的に別の値になる）。"""
    templates = PROMPT_TEMPLATES.get(prompt_version or DEFAULT_PROMPT_VERSION,
                                     PROMPT_TEMPLATES[DEFAULT_PROMPT_VERSION])
    tpl_key = "verify" if mode == "verify" else "transcribe"
    return templates[tpl_key]


def tag_config_of(ctx):
    """この ``ctx`` で実行すると raw に残るはずの「tag の設定」。"""
    return {"mode": _expected_stack_mode(ctx.mode), "model": ctx.model,
            "guides": ctx.guides, "maxThinkingTokens": ctx.max_thinking_tokens,
            "promptVersion": _expected_prompt_version(
                ctx.mode, ctx.prompt_version)}


def prompt_version_tag_for_template(template_name):
    """テンプレート名（raw の ``promptVersion``、例 ``"notes-verify-v2"``）から
    版タグ（``"v1"``/``"v2"``）を逆引きする。``resynth`` が raw から ``AiContext`` を
    復元するときに使う（見つからなければ ``None``——``DEFAULT_PROMPT_VERSION`` に
    フォールバックする）。"""
    for tag, templates in PROMPT_TEMPLATES.items():
        if template_name in templates.values():
            return tag
    return None


def derive_tag_config(raw_dir):
    """``raw_dir`` の ``stack-*.json`` から tag の設定を復元する。

    ファイル間で食い違っていれば（あってはならないはずだが、この一貫性チェックが
    導入される前に作られた raw が混ざっている場合などに）``AiError``。raw が
    1 つも無ければ ``None``。
    """
    if not os.path.isdir(raw_dir):
        return None
    config = None
    culprit = None
    for name in sorted(os.listdir(raw_dir)):
        if not (name.startswith("stack-") and name.endswith(".json")):
            continue
        data = _read_json(os.path.join(raw_dir, name))
        if not data:
            continue
        have = {"mode": data.get("mode"), "model": data.get("model"),
               "guides": data.get("guides"),
               "maxThinkingTokens": data.get("maxThinkingTokens"),
               "promptVersion": data.get("promptVersion")}
        if config is None:
            config, culprit = have, name
        elif have != config:
            raise AiError(
                "tag の raw ファイル間で設定が食い違っています（%s: %r と %s: %r）。"
                % (culprit, config, name, have))
    return config


def _ensure_tag_config_matches(ctx):
    """同じ tag に、既存 raw と違う設定（mode/model/guides/プロンプト版/思考上限）で
    実行しようとしていないか確認する。食い違えば ``AiError``（呼び出しは一切しない。
    ``--dry-run`` も含めてこのチェックの後で分岐する）。"""
    existing = derive_tag_config(ctx.raw_dir)
    if existing is None:
        return
    want = tag_config_of(ctx)
    if existing != want:
        raise AiError(
            "tag '%s' は既に別の設定で実行されています（既存: %r、今回の指定: %r）。"
            "別の --tag を使うか、モード/モデル/目盛り/--max-thinking-tokens を"
            "既存の実行と揃えてください。" % (ctx.tag, existing, want))


# --------------------------------------------------------------------------- raw からの再合成

def _resynth_marks(ctx, write=True):
    """tag の ``raw/`` にある**全ユニット**から marks.json を作り直す（呼び出しなし）。

    ``run`` は対象 idx を処理した後、必ずこれを呼んで tag 全体の marks.json を書き直す
    （``--idx`` を分けて複数回実行しても、前回分のマークが上書きで消えないようにするため）。
    ``resynth`` サブコマンドからも直接呼ばれる。
    """
    allocator = MarkIdAllocator()
    rule_by_cell = _load_rule_marks_by_cell(ctx.run_dir)
    all_marks = []
    all_disagreements = []
    idxs = []
    unit_by_idx = {}
    total_calls = 0
    total_duration = 0
    total_cost = 0.0

    stack_files = []
    if os.path.isdir(ctx.raw_dir):
        stack_files = sorted(f for f in os.listdir(ctx.raw_dir)
                             if f.startswith("stack-") and f.endswith(".json"))
    for fname in stack_files:
        try:
            idx = int(fname[len("stack-"):-len(".json")])
        except ValueError:
            continue
        data = _read_json(os.path.join(ctx.raw_dir, fname))
        if data is None:
            continue
        unit = build_stack_unit(ctx, idx)
        if unit is None:
            continue
        final = dict(data.get("final") or {})
        calls = data.get("callCount") or 0
        duration = data.get("durationMsTotal") or 0
        cost = data.get("costUsdTotal") or 0.0
        # twopass: 同じ idx の recheck raw（あれば）で該当パートの結果を上書きする。
        mismatched = []
        for pid in unit["parts"]:
            rp = os.path.join(ctx.raw_dir, "cell-%04d-%s-recheck.json" % (idx, pid))
            rdata = _read_json(rp)
            if rdata is not None:
                final[pid] = (rdata.get("final") or {}).get(pid, final.get(pid))
                calls += rdata.get("callCount") or 0
                duration += rdata.get("durationMsTotal") or 0
                cost += rdata.get("costUsdTotal") or 0.0
                mismatched.append(pid)
        # この raw の mode が "transcribe" なら（純 transcribe 単独実行、または twopass の
        # 1 パス目）、recheck で上書きされなかったパートは verdict に関係なく比較する
        # （synthesize_marks の always_diff_parts。バグ修正、docs/specs/review-ai.md §8）。
        always_diff_parts = set()
        if data.get("mode") == "transcribe":
            always_diff_parts = set(unit["parts"]) - set(mismatched)
        marks, disagreements = synthesize_marks(
            ctx, idx, unit, final, allocator, rule_by_cell,
            evidence_extra=({"twopassMismatched": mismatched} if mismatched else None),
            always_diff_parts=always_diff_parts)
        all_marks.extend(marks)
        all_disagreements.extend(disagreements)
        idxs.append(idx)
        unit_by_idx[idx] = unit
        total_calls += calls
        total_duration += duration
        total_cost += cost

    auto_tie_ids = []
    if ctx.tie_pairing:
        auto_tie_ids = pair_boundary_ties(all_marks, unit_by_idx, allocator)

    marks_doc = {"version": 1, "phase": "notes", "marks": all_marks,
                "disagreements": all_disagreements}
    stats = {"idxs": sorted(idxs), "totalCalls": total_calls,
             "totalDurationMs": total_duration, "totalCostUsd": total_cost,
             "markCount": len(all_marks), "disagreementCount": len(all_disagreements),
             "tiePairing": bool(ctx.tie_pairing), "autoTiePairCount": len(auto_tie_ids),
             "autoTiePairMarkIds": auto_tie_ids}
    if write:
        _write_json_atomic(os.path.join(ctx.tag_dir, "marks.json"), marks_doc)
    return marks_doc, stats


def _write_meta(ctx, run_entry=None):
    """``_resynth_marks`` の集計 + （あれば）今回の実行 1 件分の履歴で meta.json を書く。"""
    _marks_doc, agg_stats = _resynth_marks(ctx, write=True)
    existing_meta = _read_json(os.path.join(ctx.tag_dir, "meta.json"), {}) or {}
    history = list(existing_meta.get("runs") or [])
    if run_entry is not None:
        history.append(run_entry)
    meta = {
        "tag": ctx.tag, "phase": 2, "config": tag_config_of(ctx),
        "idxs": agg_stats["idxs"], "totalCalls": agg_stats["totalCalls"],
        "totalDurationMs": agg_stats["totalDurationMs"],
        "totalCostUsd": agg_stats["totalCostUsd"],
        "markCount": agg_stats["markCount"],
        "disagreementCount": agg_stats["disagreementCount"],
        "runs": history,
    }
    _write_json_atomic(os.path.join(ctx.tag_dir, "meta.json"), meta)
    return meta


# --------------------------------------------------------------------------- run / resynth / promote

def run(ctx, idx_list, dry_run=False):
    """対象 idx を実行し、tag 全体の ``marks.json``/``meta.json`` を作り直す。

    同じ tag に別の設定（mode/model/guides/思考上限）で実行しようとした場合は、
    呼び出しを一切せず ``AiError`` で止まる（``_ensure_tag_config_matches``）。
    """
    _ensure_tag_config_matches(ctx)
    started = time.time()
    if dry_run:
        out = []
        for idx in idx_list:
            unit = build_stack_unit(ctx, idx)
            if unit is None:
                out.append({"idx": idx, "skipped": True})
                continue
            if ctx.mode == "twopass":
                prompt, pv, images = render_stack_prompt(
                    unit, "transcribe", ctx.part_names, prompt_version=ctx.prompt_version)
            else:
                prompt, pv, images = render_stack_prompt(
                    unit, ctx.mode, ctx.part_names, prompt_version=ctx.prompt_version)
            out.append({"idx": idx, "promptVersion": pv, "images": images,
                        "promptChars": len(prompt)})
        return {"dryRun": True, "stacks": out}

    allocator = MarkIdAllocator()
    rule_by_cell = _load_rule_marks_by_cell(ctx.run_dir)
    per_stack = []

    if ctx.jobs > 1 and ctx.mode != "twopass":
        with ThreadPoolExecutor(max_workers=ctx.jobs) as ex:
            futures = {ex.submit(run_stack, ctx, idx): idx for idx in idx_list}
            results = {}
            for fut in futures:
                idx = futures[fut]
                results[idx] = fut.result()
        per_stack = [results[idx] for idx in idx_list]
    else:
        for idx in idx_list:
            if ctx.mode == "twopass":
                res, _marks, _disagreements = run_twopass_stack(
                    ctx, idx, allocator, rule_by_cell)
            else:
                res = run_stack(ctx, idx)
            per_stack.append(res)

    this_run_duration = sum(r.get("durationMsTotal") or 0
                            for r in per_stack if not r.get("skipped"))
    this_run_cost = sum(r.get("costUsdTotal") or 0.0
                        for r in per_stack if not r.get("skipped"))
    n_attempted = sum(1 for r in per_stack if not r.get("skipped"))
    n_cached = sum(1 for r in per_stack if r.get("cached"))

    run_entry = {
        "idxs": list(idx_list), "startedAt": started, "finishedAt": time.time(),
        "totalCalls": ctx.call_count, "totalDurationMs": this_run_duration,
        "totalCostUsd": this_run_cost, "cacheHits": n_cached,
        "cacheMisses": n_attempted - n_cached,
    }
    meta = _write_meta(ctx, run_entry=run_entry)
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"))
    return {"meta": meta, "marks": marks_doc, "stacks": per_stack}


def resynth(run_dir, tag, tie_pairing=True):
    """呼び出しなしで、tag の ``raw/`` から ``marks.json``/``meta.json`` を作り直す。

    設定（mode/model/guides/思考上限/プロンプト版）は raw から復元する（指定不要。
    指定できる余地を残すと「違う設定で無理やり混ぜる」抜け道になるため、あえて
    持たない）。``tie_pairing``（小節線をまたぐタイの自動対応付け、§4.1）だけは
    raw の内容に影響しない後処理なので、呼び出しのたびに選べる
    （``--no-tie-pairing`` で同じ tag を「突き合わせあり/なし」で比べられる）。
    """
    tag_dir = os.path.join(run_dir, "phase2", "ai-runs", tag)
    raw_dir = os.path.join(tag_dir, "raw")
    config = derive_tag_config(raw_dir)
    if config is None:
        raise AiError("tag '%s' に raw がありません: %s" % (tag, raw_dir))
    prompt_version = prompt_version_tag_for_template(config.get("promptVersion")) \
        or DEFAULT_PROMPT_VERSION
    ctx = AiContext(run_dir, tag, mode=config["mode"], model=config["model"],
                    guides=bool(config["guides"]),
                    max_thinking_tokens=config.get("maxThinkingTokens"),
                    prompt_version=prompt_version, tie_pairing=tie_pairing)
    meta = _write_meta(ctx, run_entry=None)
    marks_doc = _read_json(os.path.join(ctx.tag_dir, "marks.json"))
    return {"meta": meta, "marks": marks_doc}


def promote(run_dir, tag):
    """``ai-runs/<tag>/marks.json`` を ``phase2/marks.json`` に反映する（rule と統合、
    既存の ai/ai+rule マークは入れ替え）。"""
    tag_marks_path = os.path.join(run_dir, "phase2", "ai-runs", tag, "marks.json")
    tag_doc = _read_json(tag_marks_path)
    if tag_doc is None:
        raise AiError("run の結果がありません: %s" % tag_marks_path)
    new_ai_marks = tag_doc.get("marks") or []
    disagreements = tag_doc.get("disagreements") or []

    marks_path = os.path.join(run_dir, "phase2", "marks.json")
    doc = _read_json(marks_path, {"version": 1, "phase": "notes", "marks": []})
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
            continue  # source:"ai+rule" のマークに統合されたので、単独の rule マークは消す
        if m.get("source") in ("ai", "ai+rule"):
            sc = m.get("scope") or {}
            cells = set("%s:%d" % (pid, i)
                       for pid in sc.get("parts") or []
                       for i in range(sc.get("from", 0), sc.get("to", sc.get("from", 0)) + 1))
            if cells & covered_cells:
                continue  # このタグの新しい ai マークで置き換える
        m = copy.deepcopy(m)
        if m.get("id") in disagree_by_mark:
            m["aiDisagrees"] = True
            m["aiDisagreements"] = disagree_by_mark[m["id"]]
        kept.append(m)

    merged = kept + list(new_ai_marks)
    merged.sort(key=lambda m: (m["scope"]["from"], m["id"]))
    out_doc = {"version": 1, "phase": "notes", "marks": merged}
    _write_json_atomic(marks_path, out_doc)
    return out_doc


# --------------------------------------------------------------------------- ヒント付き再提案（M3）

#: repropose の raw/tag ディレクトリ名（``phase2/ai-runs/_repropose/``）。通常の
#: tag 名と衝突しないようアンダースコア始まりにしてある。
REPROPOSE_TAG = "_repropose"
REPROPOSE_PROMPT_TEMPLATE = "notes-repropose-v1"

_HINT_MARK_ID_RE = re.compile(r"^p2-(\d+)-([^-]+)-h(\d+)$")
_AUTO_MARK_ID_RE = re.compile(r"^p2-(\d+)-([^-]+)-a(\d+)$")


def _progress(*parts):
    """UI サーバが tail できるよう、進捗を stderr に 1 行ずつ出す
    （``start`` / ``calling`` / ``parsed`` / ``done``）。"""
    sys.stderr.write("[repropose] " + " ".join(str(p) for p in parts) + "\n")
    sys.stderr.flush()


def _mark_by_id(marks, mark_id):
    for m in marks:
        if m.get("id") == mark_id:
            return m
    return None


def _single_cell_scope(mark):
    """マークの ``scope`` から ``(part_id, idx)`` を取り出す。

    再提案の対象は「1 パート × 1 小節」のセルだけ（仕様 §6 再提案）。スタック
    スコープ（複数パート）や範囲スコープ（``from != to``）は :class:`AiError`。
    提案の無い ``rule`` マークでも、パートと idx さえ決まればよい。
    """
    sc = mark.get("scope") or {}
    parts = sc.get("parts") or []
    if len(parts) != 1:
        raise AiError(
            "再提案は 1 パートのマークにのみ対応しています（scope.parts=%r）。"
            "複数パート（スタック）スコープは対象外です。" % (parts,))
    lo = sc.get("from")
    hi = sc.get("to", lo)
    if lo is None or hi is None or int(lo) != int(hi):
        raise AiError(
            "再提案は 1 小節のマークにのみ対応しています（scope.from=%r, to=%r）"
            % (lo, hi))
    return parts[0], int(lo)


def _proposal_events_text(mark, part_id, fallback_content):
    """マークの提案（無ければ ``fallback_content``）のイベント列テキスト。"""
    measures = (mark.get("proposal") or {}).get("measures") or {}
    contents = measures.get(part_id)
    content = contents[0] if contents else fallback_content
    return "\n".join(evtext.voices_to_lines(content["voices"])) or "(なし)"


def render_repropose_prompt(unit, part_id, hint_text, current_text, proposal_text,
                            part_names):
    """ヒント付き再提案（1 セル）のプロンプトを組み立てる。

    ``unit`` は :func:`build_stack_unit` が返すスタック全体から、対象パートだけを
    残した「ミニ unit」（``run_twopass_stack`` の recheck と同じパターン。
    ``stackImage``/``contextImage`` はスタック全体のものをそのまま流用する）。
    """
    tpl = load_template(REPROPOSE_PROMPT_TEMPLATE)
    info = unit["parts"][part_id]
    subst = {
        "idx": str(unit["idx"]), "part_id": part_id,
        "part_name": part_names.get(part_id, part_id),
        "attrs_line": attrs_line(info["content"]["attributes"]),
        "guides_image": info["cropGuides"] or info["cropAi"] or "(なし)",
        "stack_image": unit.get("stackImage") or "(なし)",
        "context_image": unit.get("contextImage") or "(なし)",
        "current_text": current_text or "(なし)",
        "proposal_text": proposal_text or "(なし)",
        "hint_text": hint_text,
        "tie_in_block": _tie_in_block(unit, part_names),
        "boundary_ties_block": _boundary_ties_block(unit, part_names),
        "event_format_help": EVENT_FORMAT_HELP,
    }
    prompt = tpl.safe_substitute(subst)
    images = [info["cropGuides"] or info["cropAi"], unit.get("stackImage"),
             unit.get("contextImage")]
    images = [p for p in images if p]
    return prompt, REPROPOSE_PROMPT_TEMPLATE, images


def _next_hint_mark_id(marks, idx, part_id):
    """``p2-{idx:04d}-{part}-h{n}``。既存の hint マークの最大 n + 1 を使う
    （supersede を繰り返しても id が衝突しない）。"""
    max_n = 0
    for m in marks:
        mm = _HINT_MARK_ID_RE.match(m.get("id") or "")
        if mm and int(mm.group(1)) == idx and mm.group(2) == part_id:
            max_n = max(max_n, int(mm.group(3)))
    return "p2-%04d-%s-h%d" % (idx, part_id, max_n + 1)


def _seed_allocator_from_marks(allocator, marks):
    """``MarkIdAllocator`` を既存 marks の ``...-a{n}`` id から先読みしておく。

    ``pair_boundary_ties`` は新規の自動タイマークを作るとき ``allocator.next()``
    で ``p2-{idx}-{part}-a{n}`` を採番する。通常の ``_resynth_marks`` は
    marks.json を毎回丸ごと作り直すのでこの心配は無いが、``repropose`` は
    既存の marks.json に**追記**するため、真っさらな allocator を使うと
    その (idx, part) に既に ``a1`` 等の id がある場合に衝突しうる。事前に
    最大値を読み込んでおくことで衝突を避ける。
    """
    for m in marks:
        mm = _AUTO_MARK_ID_RE.match(m.get("id") or "")
        if not mm:
            continue
        key = (int(mm.group(1)), mm.group(2))
        n = int(mm.group(3))
        if n > allocator._n.get(key, 0):
            allocator._n[key] = n
    return allocator


def _repropose_raw_dir(run_dir):
    return os.path.join(run_dir, "phase2", "ai-runs", REPROPOSE_TAG, "raw")


def _next_repropose_attempt_n(raw_dir, mark_id):
    """``{mark_id}-{n}.json`` の次の ``n``（1 始まり）。"""
    if not os.path.isdir(raw_dir):
        return 1
    prefix = mark_id + "-"
    max_n = 0
    for name in os.listdir(raw_dir):
        if not (name.startswith(prefix) and name.endswith(".json")):
            continue
        suffix = name[len(prefix):-len(".json")]
        try:
            n = int(suffix)
        except ValueError:
            continue
        max_n = max(max_n, n)
    return max_n + 1


def _mini_unit_for_pairing(sc, part_id, idx):
    """タイ突き合わせ専用の最小 unit（``{"parts": {pid: {"content", "hash"}}}``）。

    ``idx`` がベースの範囲外なら ``None``。
    """
    if idx < 0 or idx >= sc.measure_count(part_id):
        return None
    return {"parts": {part_id: {"content": sc.cell_content(part_id, idx),
                                "hash": sc.cell_hash(part_id, idx)}}}


def repropose(run_dir, mark_id, hint, model=DEFAULT_MODEL, claude_bin=None,
             timeout=None, max_thinking_tokens=None, dry_run=False):
    """ヒント付き再提案（M3）。1 セル分の新しいマークを ``phase2/marks.json`` に
    追記する（仕様 docs/specs/review-ai.md 再提案節、docs/specs/review-tool.md §4.4）。

    対象は ``mark_id`` の ``scope`` が 1 パート × 1 小節に決まるマーク（``rule``
    のように提案が無いマークでもよい）。元マークが既に ``approved`` なら
    :class:`AiError`（重なりになるため再提案を拒否する）。

    戻り値: ``{"ok", "newMarkId", "reason", "durationMs", "costUsd"}``
    （``dry_run=True`` のときは呼び出しをせず ``{"dryRun": True, ...}`` を返す）。
    """
    _progress("start", "mark=%s" % mark_id)
    marks_path = os.path.join(run_dir, "phase2", "marks.json")
    doc = _read_json(marks_path, {"version": 1, "phase": "notes", "marks": []})
    marks = doc.get("marks") or []
    orig = _mark_by_id(marks, mark_id)
    if orig is None:
        raise AiError("マークが見つかりません: %s" % mark_id)
    part_id, idx = _single_cell_scope(orig)

    decisions_path = os.path.join(run_dir, "phase2", "decisions.jsonl")
    states = fold_decisions(load_decisions(decisions_path))
    if states.get(mark_id) == "approved":
        raise AiError(
            "承認済みのマークは再提案できません（%s）。重なりになるので、"
            "先に承認を取り消してください。" % mark_id)

    ctx = AiContext(run_dir, REPROPOSE_TAG, mode="verify", model=model,
                    guides=True, claude_bin=claude_bin, timeout=timeout,
                    max_thinking_tokens=max_thinking_tokens)
    stack_unit = build_stack_unit(ctx, idx)
    if stack_unit is None or part_id not in stack_unit["parts"]:
        raise AiError("セルが見つかりません: %s idx %d" % (part_id, idx))
    unit = {"idx": idx, "stackImage": stack_unit.get("stackImage"),
           "contextImage": stack_unit.get("contextImage"),
           "parts": {part_id: stack_unit["parts"][part_id]}}
    info = unit["parts"][part_id]
    current_content = info["content"]
    current_text = "\n".join(evtext.voices_to_lines(current_content["voices"])) \
        or "(なし)"
    proposal_text = _proposal_events_text(orig, part_id, current_content)

    prompt, prompt_version, images = render_repropose_prompt(
        unit, part_id, hint, current_text, proposal_text, ctx.part_names)

    if dry_run:
        _progress("done", "dry-run")
        return {"dryRun": True, "idx": idx, "part": part_id,
                "promptVersion": prompt_version, "images": images,
                "promptChars": len(prompt)}

    _progress("calling", "idx=%d part=%s model=%s" % (idx, part_id, model))
    t0 = time.time()
    final, attempts = _run_prompt_with_retry(ctx, unit, prompt, prompt_version)
    duration_ms = int((time.time() - t0) * 1000)
    cost_usd = sum(a.get("costUsd") or 0.0 for a in attempts if a.get("ok"))
    _progress("parsed", "idx=%d part=%s" % (idx, part_id))

    raw_dir = _repropose_raw_dir(run_dir)
    n = _next_repropose_attempt_n(raw_dir, mark_id)
    raw_path = os.path.join(raw_dir, "%s-%d.json" % (mark_id, n))
    raw_doc = {
        "markId": mark_id, "idx": idx, "part": part_id, "model": model,
        "maxThinkingTokens": max_thinking_tokens, "promptVersion": prompt_version,
        "hint": hint, "cellHash": info["hash"],
        "prompt": prompt, "images": images,
        "attempts": [_strip_attempt(a) for a in attempts],
        "final": final, "durationMs": duration_ms, "costUsd": cost_usd,
    }
    _write_json_atomic(raw_path, raw_doc)

    ai_part = final.get(part_id) or {}
    if ai_part.get("verdict") == "unreadable":
        _progress("done", "unreadable")
        return {"ok": False, "newMarkId": None,
                "reason": ai_part.get("reason") or "AI が判読不能と回答しました",
                "durationMs": duration_ms, "costUsd": cost_usd}

    if ai_part.get("voices"):
        new_content = evtext.voices_to_content(
            current_content["attributes"], current_content["midAttributes"],
            ai_part["voices"])
    else:
        new_content = current_content

    diff = evtext.diff_cell_content(current_content, new_content)
    if not diff:
        _progress("done", "no-diff")
        return {"ok": True, "newMarkId": None,
                "reason": "ヒントを踏まえた再提案は現状と同じでした（差分なし）",
                "durationMs": duration_ms, "costUsd": cost_usd}

    category = _category_from_diff(diff)
    new_id = _next_hint_mark_id(marks, idx, part_id)
    cell_key = "%s:%d" % (part_id, idx)
    evidence = {"hint": hint, "model": model, "promptVersion": prompt_version,
               "originalMark": mark_id,
               "crop": info["cropGuides"] or info["cropAi"]}
    if max_thinking_tokens is not None:
        evidence["maxThinkingTokens"] = max_thinking_tokens
    new_mark = {
        "id": new_id, "phase": "notes",
        "scope": {"parts": [part_id], "from": idx, "to": idx},
        "baseHash": {cell_key: info["hash"]},
        "source": "hint", "category": category,
        "confidence": round(float(ai_part.get("confidence") or 0.5), 3),
        "reason": ai_part.get("reason") or "ヒントに基づく再提案",
        "evidence": evidence,
        "proposal": {"measures": {part_id: [new_content]}},
        "supersedes": mark_id,
    }

    all_marks = list(marks) + [new_mark]

    # 小節線をまたぐタイの自動対応付け（review-ai.md §4.1）を、この 1 マークにも
    # 効かせる。隣のセル（idx-1 / idx+1）に既存の ai/ai+rule/hint マークが
    # あればそれを、無ければベースの現状内容を「今のところの有効内容」として使う。
    unit_by_idx = {}
    for i in (idx - 1, idx, idx + 1):
        mu = _mini_unit_for_pairing(ctx.sc, part_id, i)
        if mu is not None:
            unit_by_idx[i] = mu
    allocator = _seed_allocator_from_marks(MarkIdAllocator(), all_marks)
    auto_tie_ids = pair_boundary_ties(all_marks, unit_by_idx, allocator,
                                      sources=("ai", "ai+rule", "hint"))

    out_doc = {"version": doc.get("version", 1), "phase": doc.get("phase", "notes"),
              "marks": all_marks}
    if "disagreements" in doc:
        out_doc["disagreements"] = doc["disagreements"]
    _write_json_atomic(marks_path, out_doc)

    _progress("done", "newMarkId=%s" % new_id)
    return {"ok": True, "newMarkId": new_id,
            "reason": new_mark["reason"], "durationMs": duration_ms,
            "costUsd": cost_usd, "autoTiePairIds": auto_tie_ids}
