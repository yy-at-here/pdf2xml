#!/usr/bin/env python3
"""正解データ（truth/page-N.json）の自己検証と、現出力との差分要約。

    python3 bin/review_truth_check.py \
        --xml output-run3-p1-4/korngold_quartet.musicxml \
        --truth runs/korngold_quartet/p1-4/truth/page-1.json

検査項目:
  (i)   CellContent として妥当か（convert.build_measure で小節が作れ、作った小節から
        cell_content し直すと元に戻るか）
  (ii)  各声部の onset が音価の累積と一致するか
  (iii) 合計が attributes の拍子を満たすか（idx 0 の弱起は除外）
  (iv)  タイの start と次セルの stop が対になっているか
  (v)   現出力との差分の要約（セルごとに一致/不一致と差の種類）

終了コード: 0 = すべて合格、1 = 使い方の誤り、2 = (i)-(iv) のいずれかに不合格。
(v) は情報表示のみで終了コードに影響しない。
"""
from __future__ import print_function

import argparse
import copy
import json
import os
import sys
from fractions import Fraction

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)  # the review/ package lives at the repo root

from review import convert  # noqa: E402
from review.score import Score, parse_frac, voice_sort_key  # noqa: E402

PARTS = ["P1", "P2", "P3", "P4"]


# ---------------------------------------------------------------- 共通ユーティリティ

def cell_key(part_id, idx):
    return "%s:%d" % (part_id, idx)


def split_key(key):
    part_id, idx = key.split(":")
    return part_id, int(idx)


def time_beats(time_str):
    """拍子から 4 分音符単位の長さを出す。不明なら None。"""
    if not time_str:
        return None
    try:
        beats, beat_type = time_str.split("/")
        return Fraction(int(beats) * 4, int(beat_type))
    except (ValueError, ZeroDivisionError):
        return None


def norm_event(e):
    """比較用にイベントを正規化する（順序非依存な tie/tuplet 表現にする）。"""
    return (
        str(Fraction(e.get("onset", "0"))),
        str(Fraction(e.get("dur", "0"))),
        e.get("type"),
        int(e.get("dots") or 0),
        tuple(e.get("pitches") or []),
        tuple(sorted((e.get("tie") or {}).items())),
        e.get("tuplet"),
        e.get("tupletNormal"),
        bool(e.get("grace")),
        bool(e.get("measureRest")),
        bool(e.get("hidden")),
    )


def norm_content(content):
    voices = {}
    for v, events in (content.get("voices") or {}).items():
        voices[v] = [norm_event(e) for e in
                     sorted(events, key=lambda e: parse_frac(e["onset"]))]
    mids = []
    for m in (content.get("midAttributes") or []):
        mids.append(tuple(sorted((k, m[k]) for k in m if k != "index")))
    return {
        "attributes": dict(content.get("attributes") or {}),
        "midAttributes": mids,
        "voices": voices,
    }


def describe_diff(truth, actual):
    """2 つの CellContent の差の「種類」をざっくり並べる。"""
    kinds = []
    ta, aa = truth.get("attributes") or {}, actual.get("attributes") or {}
    for field in ("time", "timeSymbol", "key", "clef"):
        if ta.get(field) != aa.get(field):
            kinds.append("attr:%s(%s->%s)" % (field, aa.get(field), ta.get(field)))
    tm = norm_content(truth)["midAttributes"]
    am = norm_content(actual)["midAttributes"]
    if tm != am:
        kinds.append("midAttributes")

    tv = norm_content(truth)["voices"]
    av = norm_content(actual)["voices"]
    if set(tv) != set(av):
        only_t = sorted(set(tv) - set(av))
        only_a = sorted(set(av) - set(tv))
        if only_a:
            kinds.append("voice-extra:%s" % ",".join(only_a))
        if only_t:
            kinds.append("voice-missing:%s" % ",".join(only_t))
    for v in sorted(set(tv) & set(av), key=voice_sort_key):
        t_ev, a_ev = tv[v], av[v]
        if t_ev == a_ev:
            continue
        if len(t_ev) != len(a_ev):
            kinds.append("count(v%s):%d->%d" % (v, len(a_ev), len(t_ev)))
        t_by_onset = dict((e[0], e) for e in t_ev)
        a_by_onset = dict((e[0], e) for e in a_ev)
        seen = set()
        for onset in sorted(set(t_by_onset) | set(a_by_onset),
                            key=lambda s: Fraction(s)):
            te, ae = t_by_onset.get(onset), a_by_onset.get(onset)
            if te is None or ae is None:
                seen.add("onset-shift")
                continue
            if te[4] != ae[4]:
                seen.add("pitch")
            if (te[1], te[2], te[3]) != (ae[1], ae[2], ae[3]):
                seen.add("duration")
            if te[5] != ae[5]:
                seen.add("tie")
            if (te[6], te[7]) != (ae[6], ae[7]):
                seen.add("tuplet")
        for k in sorted(seen):
            kinds.append("%s(v%s)" % (k, v))
    return kinds


# ---------------------------------------------------------------- 検査

def check_roundtrip(key, content, report):
    """(i) build_measure で小節が作れ、cell_content し直すと一致するか。"""
    divisions = 1
    for v in (content.get("voices") or {}).values():
        for e in v:
            for value in (e.get("onset"), e.get("dur")):
                divisions = divisions * Fraction(value).denominator // _gcd(
                    divisions, Fraction(value).denominator)
    divisions = max(1, divisions)
    try:
        measure = convert.build_measure(
            copy.deepcopy(content), divisions, number="1",
            implicit=False, with_attributes=True)
        xml = "<score-partwise version=\"3.1\"><part-list>" \
              "<score-part id=\"P1\"><part-name>x</part-name></score-part>" \
              "</part-list><part id=\"P1\">%s</part></score-partwise>" % (
                  _serialize(measure))
        score = Score.from_string(xml)
        back = score.cell_content("P1", 0)
    except Exception as exc:  # noqa: BLE001
        report.append((key, "(i) build_measure に失敗: %s" % exc))
        return
    want, got = norm_content(content), norm_content(back)
    if want["voices"] != got["voices"]:
        report.append((key, "(i) 往復でイベント列が変わった\n    want=%s\n    got =%s"
                       % (want["voices"], got["voices"])))
    if want["midAttributes"] != got["midAttributes"]:
        report.append((key, "(i) 往復で midAttributes が変わった: %s -> %s"
                       % (want["midAttributes"], got["midAttributes"])))


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def _serialize(el):
    from review.score import serialize_element
    return serialize_element(el)


def check_onsets(key, content, report):
    """(ii) 各声部で onset が音価の累積と一致するか。"""
    for v, events in sorted((content.get("voices") or {}).items(),
                            key=lambda kv: voice_sort_key(kv[0])):
        cursor = Fraction(0)
        for i, e in enumerate(sorted(events, key=lambda x: parse_frac(x["onset"]))):
            onset = parse_frac(e["onset"])
            if e.get("grace"):
                if onset != cursor:
                    report.append((key, "(ii) voice %s #%d 装飾音の onset %s が "
                                        "累積 %s と違う" % (v, i, onset, cursor)))
                continue
            if onset != cursor:
                report.append((key, "(ii) voice %s #%d onset=%s だが累積は %s"
                               % (v, i, onset, cursor)))
                cursor = onset
            cursor += parse_frac(e.get("dur") or 0)


def check_fill(key, content, report, implicit):
    """(iii) 合計が拍子を満たすか。"""
    expected = time_beats((content.get("attributes") or {}).get("time"))
    if expected is None:
        report.append((key, "(iii) 拍子が null で長さを判定できない"))
        return
    for v, events in sorted((content.get("voices") or {}).items(),
                            key=lambda kv: voice_sort_key(kv[0])):
        total = sum((parse_frac(e.get("dur") or 0)
                     for e in events if not e.get("grace")), Fraction(0))
        if total != expected:
            if implicit and total < expected:
                continue
            report.append((key, "(iii) voice %s の合計 %s が拍子 %s（=%s）と違う"
                           % (v, total, content["attributes"]["time"], expected)))


def check_ties(truth_cells, idx_range, report):
    """(iv) タイの start と次セルの stop が対になっているか。"""
    lo, hi = idx_range
    for part_id in PARTS:
        for idx in range(lo, hi + 1):
            content = truth_cells.get(cell_key(part_id, idx))
            if content is None:
                continue
            events = []
            for v, evs in (content.get("voices") or {}).items():
                for e in evs:
                    events.append((parse_frac(e["onset"]), v, e))
            events.sort(key=lambda t: (t[0], voice_sort_key(t[1])))

            # 小節内で「今開いているタイ」を持ち回る
            open_from_prev = _open_ties(truth_cells, part_id, idx - 1, lo)
            hanging = dict(open_from_prev)
            for onset, v, e in events:
                ties = e.get("tie") or {}
                for name, kind in sorted(ties.items()):
                    if name not in (e.get("pitches") or []):
                        report.append((cell_key(part_id, idx),
                                       "(iv) tie のキー %s が pitches に無い（onset %s）"
                                       % (name, onset)))
                    if "stop" in kind:
                        if hanging.pop(name, None) is None:
                            report.append((cell_key(part_id, idx),
                                           "(iv) onset %s の %s に stop があるが"
                                           "対応する start が無い" % (onset, name)))
                    if "start" in kind:
                        hanging[name] = onset
            for name, onset in sorted(hanging.items()):
                nxt = truth_cells.get(cell_key(part_id, idx + 1))
                if nxt is None:
                    if idx == hi:
                        continue  # ページ末はページ外へ続きうる
                    report.append((cell_key(part_id, idx),
                                   "(iv) onset %s の %s の tie start が閉じない"
                                   % (onset, name)))
                    continue
                if not _starts_with_stop(nxt, name):
                    report.append((cell_key(part_id, idx),
                                   "(iv) onset %s の %s の tie start に対する stop が"
                                   "次セル %s に無い"
                                   % (onset, name, cell_key(part_id, idx + 1))))

            # (iv-b) セル末尾と次セル先頭が同音高なのに片方にしかタイが無い／
            #        どちらにも無い（= 小節線をまたぐタイの書き落とし候補）
            if idx < hi:
                nxt = truth_cells.get(cell_key(part_id, idx + 1))
                if nxt is not None:
                    for name, why in _boundary_warnings(content, nxt):
                        report.append((cell_key(part_id, idx),
                                       "(iv) 小節境界 %s->%s の %s: %s"
                                       % (idx, idx + 1, name, why)))


def _open_ties(truth_cells, part_id, idx, lo):
    """idx セルの末尾で開いたままのタイ（音名 -> onset）。"""
    if idx < lo:
        return {}
    content = truth_cells.get(cell_key(part_id, idx))
    if content is None:
        return {}
    hanging = {}
    events = []
    for v, evs in (content.get("voices") or {}).items():
        for e in evs:
            events.append((parse_frac(e["onset"]), v, e))
    events.sort(key=lambda t: (t[0], voice_sort_key(t[1])))
    for onset, _v, e in events:
        for name, kind in sorted((e.get("tie") or {}).items()):
            if "stop" in kind:
                hanging.pop(name, None)
            if "start" in kind:
                hanging[name] = onset
    return hanging


def _edge_events(content, last):
    """セル末尾（last=True）または先頭（last=False）の同 onset イベント群。"""
    events = []
    for v, evs in (content.get("voices") or {}).items():
        for e in evs:
            events.append((parse_frac(e["onset"]), v, e))
    if not events:
        return []
    events.sort(key=lambda t: (t[0], voice_sort_key(t[1])))
    edge = events[-1][0] if last else events[0][0]
    return [e for (o, _v, e) in events if o == edge]


def _boundary_warnings(content, nxt):
    """境界の同音高とタイの整合を見る。戻り値は (音名, 説明) の列。

    小節線（とくに段の切れ目）をまたぐタイは、XML でも過去の目視でも落ちやすい。
    同音高が並んでいるのにタイが片側にしか無い／両側とも無い場合を候補として出す
    （同音の打ち直しなら正常なので、両側とも無い場合は「要確認」の情報として扱う）。
    """
    out = []
    last = _edge_events(content, True)
    first = _edge_events(nxt, False)
    lp = set(p for e in last for p in (e.get("pitches") or []))
    np_ = set(p for e in first for p in (e.get("pitches") or []))
    lt, nt = {}, {}
    for e in last:
        lt.update(e.get("tie") or {})
    for e in first:
        nt.update(e.get("tie") or {})
    for name in sorted(lp & np_):
        a = "start" in lt.get(name, "")
        b = "stop" in nt.get(name, "")
        if a and not b:
            out.append((name, "前セルに tie start があるが次セル先頭に stop が無い"))
        elif b and not a:
            out.append((name, "次セル先頭に tie stop があるが前セルに start が無い"))
    return out


def _starts_with_stop(content, name):
    events = []
    for v, evs in (content.get("voices") or {}).items():
        for e in evs:
            events.append((parse_frac(e["onset"]), e))
    if not events:
        return False
    events.sort(key=lambda t: t[0])
    first_onset = events[0][0]
    for onset, e in events:
        if onset != first_onset:
            break
        if "stop" in (e.get("tie") or {}).get(name, ""):
            return True
    return False


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xml", required=True, help="現出力の MusicXML")
    ap.add_argument("--truth", required=True, help="truth/page-N.json")
    ap.add_argument("--quiet", action="store_true", help="(v) の一致セルを省く")
    args = ap.parse_args(argv)

    with open(args.truth) as fp:
        doc = json.load(fp)
    cells = doc.get("cells") or {}
    lo, hi = doc.get("idxRange") or [0, 0]
    score = Score.load(args.xml)

    report = []

    print("== 正解データ: %s（page %s, idx %d..%d, %d セル）"
          % (args.truth, doc.get("page"), lo, hi, len(cells)))

    expected_keys = set(cell_key(p, i) for p in PARTS for i in range(lo, hi + 1))
    missing = sorted(expected_keys - set(cells))
    extra = sorted(set(cells) - expected_keys)
    if missing:
        report.append(("-", "セルが足りない: %s" % ", ".join(missing)))
    if extra:
        report.append(("-", "範囲外のセルがある: %s" % ", ".join(extra)))

    for key in sorted(cells, key=lambda k: (split_key(k)[1], split_key(k)[0])):
        content = cells[key]
        part_id, idx = split_key(key)
        check_roundtrip(key, content, report)
        check_onsets(key, content, report)
        check_fill(key, content, report, implicit=(idx == lo))

    check_ties(cells, (lo, hi), report)

    # ---- 情報: 小節境界で同音高だがタイが無い組（打ち直しなら正常。要目視）
    print("\n== 情報: 小節境界で同音高だがタイが無い組（打ち直しか書き落としかは画像で確認）")
    n_same = 0
    for part_id in PARTS:
        for idx in range(lo, hi):
            a, b = cells.get(cell_key(part_id, idx)), cells.get(cell_key(part_id, idx + 1))
            if a is None or b is None:
                continue
            last, first = _edge_events(a, True), _edge_events(b, False)
            lt, nt = {}, {}
            for e in last:
                lt.update(e.get("tie") or {})
            for e in first:
                nt.update(e.get("tie") or {})
            lp = set(p for e in last for p in (e.get("pitches") or []))
            np_ = set(p for e in first for p in (e.get("pitches") or []))
            for name in sorted(lp & np_):
                if "start" not in lt.get(name, "") and "stop" not in nt.get(name, ""):
                    n_same += 1
                    print("  %s idx %d->%d  %s" % (part_id, idx, idx + 1, name))
    if not n_same:
        print("  （該当なし）")

    # ---- (v) 現出力との差分
    print("\n== (v) 現出力との差分")
    same = 0
    diffs = []
    for key in sorted(cells, key=lambda k: (split_key(k)[1], split_key(k)[0])):
        part_id, idx = split_key(key)
        try:
            actual = score.cell_content(part_id, idx)
        except (IndexError, KeyError):
            diffs.append((key, ["現出力にセルが無い"]))
            continue
        truth = cells[key]
        if norm_content(truth) == norm_content(actual):
            same += 1
            if not args.quiet:
                print("  %-6s 一致" % key)
            continue
        kinds = describe_diff(truth, actual) or ["（差の種類を特定できず）"]
        diffs.append((key, kinds))
        print("  %-6s 不一致: %s" % (key, ", ".join(kinds)))
    print("  -- 一致 %d / 不一致 %d（計 %d）" % (same, len(diffs), len(cells)))

    # ---- (i)-(iv) の結果
    print("\n== (i) CellContent として妥当 / (ii) onset の整合 / (iii) 拍子の充足 / "
          "(iv) タイの対応")
    if report:
        for key, msg in report:
            print("  [NG] %-6s %s" % (key, msg))
        print("  -- %d 件の不合格" % len(report))
        return 2
    print("  [OK] 全 %d セルが (i)(ii)(iii)(iv) をすべて満たす"
          "（弱起 idx %d は (iii) の不足を許容）" % (len(cells), lo))
    return 0


if __name__ == "__main__":
    sys.exit(main())
