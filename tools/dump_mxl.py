#!/usr/bin/env python3
"""
dump_mxl.py -- dump a MusicXML file page-by-page / system-by-system / measure-by-measure
for the 4 parts of a string quartet score, for side-by-side comparison against page images.

stdlib only (xml.etree.ElementTree, fractions.Fraction). No PIL / lxml / music21.

Usage:
    python3 dump_mxl.py [musicxml_path] [out_dir] [--pages N]

Defaults:
    musicxml_path = <repo>/output-final/korngold_quartet.mvt1.musicxml
    out_dir        = <scratch>/dump
    --pages        = 4   (emit page-1.txt/json .. page-4.txt/json; the part/measure walk covers
                           the whole file so later pages are available by raising this number)

Output: for each page N in 1..--pages, writes:
    <out_dir>/page-N.txt    human-readable, organised page -> system -> measure -> part
    <out_dir>/page-N.json   same data as machine-readable JSON

Page/system boundaries are derived from <print new-page="yes"/> and <print new-system="yes"/>
markers in part P1 (verified identical across P1..P4 for this score -- the script re-derives
them per part and will WARN if a part disagrees).

Model of a measure's time axis: a cursor starts at 0 (quarter notes) at the top of every
<measure>. Each non-chord, non-grace <note> (or <rest>) is placed at the cursor and then
advances it by its duration; a <chord/> note is placed at the onset of the note that started
its chord group and does NOT advance the cursor; a <grace/> note is placed at the cursor and
has duration 0 (does not advance it, whether or not it carries a <duration> element);
<backup>/<forward> move the cursor directly. Durations are converted from raw MusicXML
<duration> integers (in units of <divisions> per quarter note, which can change *within* a
measure) to exact fractions of a quarter note via fractions.Fraction.
"""
import sys
import os
import json
from fractions import Fraction
import xml.etree.ElementTree as ET

DEFAULT_XML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "output-final", "korngold_quartet.mvt1.musicxml")
PART_NAMES = {
    "P1": "Violin 1",
    "P2": "Violin 2",
    "P3": "Viola",
    "P4": "Cello",
}
PART_ORDER = ["P1", "P2", "P3", "P4"]

ALTER_MAP = {-2: "bb", -1: "b", 0: "", 1: "#", 2: "##"}


def alter_str(alter_text):
    if alter_text is None:
        return ""
    try:
        a = int(alter_text)
    except ValueError:
        try:
            a = int(float(alter_text))
        except ValueError:
            return "?" + str(alter_text)
    if a in ALTER_MAP:
        return ALTER_MAP[a]
    return ("+%d" % a) if a > 0 else str(a)


def pitch_of(note):
    if note.find("rest") is not None:
        return "R"
    if note.find("unpitched") is not None:
        return "U"
    p = note.find("pitch")
    if p is None:
        return "?"
    step = p.findtext("step", "?")
    alter = p.findtext("alter")
    octave = p.findtext("octave", "?")
    return "%s%s%s" % (step, alter_str(alter), octave)


def type_str(note):
    t = note.find("type")
    if t is None or not t.text:
        r = note.find("rest")
        if r is not None and r.get("measure") == "yes":
            return "measure-rest"
        return "-"
    dots = len(note.findall("dot"))
    return t.text + ("." * dots)


def timemod_str(note):
    tm = note.find("time-modification")
    if tm is None:
        return ""
    a = tm.findtext("actual-notes")
    n = tm.findtext("normal-notes")
    if a is None or n is None:
        return ""
    return "%s:%s" % (a, n)


def tie_str(note):
    kinds = [t.get("type") for t in note.findall("tie")]
    if not kinds:
        return ""
    return "tie=" + "+".join(kinds)


def fmt_frac(fr):
    fr = Fraction(fr)
    if fr.denominator == 1:
        return str(fr.numerator)
    return "%d/%d" % (fr.numerator, fr.denominator)


def voice_sort_key(v):
    try:
        return (0, int(v))
    except (TypeError, ValueError):
        return (1, str(v))


def derive_page_system(part_elem):
    """Return list of (page, system) aligned with part_elem.findall('measure') order,
    plus a list of (idx, kind) break markers for diagnostics."""
    out = []
    breaks = []
    page = 0
    system = 0
    for idx, m in enumerate(part_elem.findall("measure")):
        pr = m.find("print")
        newpage = pr is not None and pr.get("new-page") == "yes"
        newsystem = pr is not None and pr.get("new-system") == "yes"
        if idx == 0:
            page, system = 1, 1
            breaks.append((idx, "START"))
        elif newpage:
            page += 1
            system = 1
            breaks.append((idx, "NEW-PAGE"))
        elif newsystem:
            system += 1
            breaks.append((idx, "NEW-SYSTEM"))
        out.append((page, system))
    return out, breaks


def process_measure(m, idx, state):
    """state is a dict of running divisions/beats/beat_type/symbol/fifths/clef_sign/clef_line,
    mutated in place across the whole part. Returns a dict describing this measure."""
    number = m.get("number")
    implicit = m.get("implicit")
    width = m.get("width")

    cur_pos = Fraction(0)
    last_onset = Fraction(0)
    last_onset_voice = None
    raw_events = []  # list of dicts, one per <note> in document order
    changes = []      # list of (onset_str, field, description) for attribute changes mid/at-start of measure
    voice_totals = {}

    start_state_snapshot = dict(state)

    for child in list(m):
        tag = child.tag
        if tag == "attributes":
            divs = child.find("divisions")
            if divs is not None and divs.text:
                newdiv = int(divs.text)
                if state["divisions"] != newdiv:
                    changes.append((fmt_frac(cur_pos), "divisions",
                                     "%s->%s" % (state["divisions"], newdiv)))
                state["divisions"] = newdiv
            key = child.find("key")
            if key is not None:
                f = key.findtext("fifths")
                if f is not None:
                    newf = int(f)
                    if state["fifths"] != newf:
                        changes.append((fmt_frac(cur_pos), "key",
                                         "%s->%s" % (state["fifths"], newf)))
                    state["fifths"] = newf
            time = child.find("time")
            if time is not None:
                b = time.findtext("beats")
                bt = time.findtext("beat-type")
                sym = time.get("symbol")
                if b is not None and bt is not None:
                    old = (state["beats"], state["beat_type"], state["symbol"])
                    new = (int(b), int(bt), sym)
                    if old != new:
                        old_s = ("%s/%s" % (old[0], old[1])) if old[0] is not None else "none"
                        new_s = "%s/%s" % (new[0], new[1])
                        if new[2]:
                            new_s += "[%s]" % new[2]
                        changes.append((fmt_frac(cur_pos), "time", "%s->%s" % (old_s, new_s)))
                    state["beats"], state["beat_type"], state["symbol"] = new
            clef = child.find("clef")
            if clef is not None:
                sign = clef.findtext("sign")
                line = clef.findtext("line")
                old = (state["clef_sign"], state["clef_line"])
                new = (sign, line)
                if old != new:
                    changes.append((fmt_frac(cur_pos), "clef",
                                     "%s/%s->%s/%s" % (old[0], old[1], new[0], new[1])))
                state["clef_sign"], state["clef_line"] = new
            ms = child.find("measure-style")
            if ms is not None:
                mr = ms.find("multiple-rest")
                if mr is not None:
                    changes.append((fmt_frac(cur_pos), "measure-style",
                                     "multiple-rest=%s" % mr.text))
        elif tag == "backup":
            d = child.findtext("duration")
            if d is not None and state["divisions"]:
                cur_pos -= Fraction(int(d), state["divisions"])
        elif tag == "forward":
            d = child.findtext("duration")
            if d is not None and state["divisions"]:
                cur_pos += Fraction(int(d), state["divisions"])
        elif tag == "note":
            is_chord = child.find("chord") is not None
            is_grace = child.find("grace") is not None
            dur_el = child.find("duration")
            divisions = state["divisions"] or 1
            dur = Fraction(int(dur_el.text), divisions) if dur_el is not None and dur_el.text else Fraction(0)
            voice_el = child.find("voice")
            voice = voice_el.text if voice_el is not None else "1"
            novoice = voice_el is None

            if is_chord:
                onset = last_onset
            else:
                onset = cur_pos
                last_onset = onset
                last_onset_voice = voice

            ev = {
                "onset": onset,
                "voice": voice,
                "novoice": novoice,
                "chord": is_chord,
                "grace": is_grace,
                "pitch": pitch_of(child),
                "type": type_str(child),
                "tmod": timemod_str(child),
                "tie": tie_str(child),
                "duration_raw": dur_el.text if dur_el is not None else None,
                "duration_q": dur,
                "print_object": child.get("print-object"),
            }
            raw_events.append(ev)

            if not is_chord and not is_grace:
                voice_totals[voice] = voice_totals.get(voice, Fraction(0)) + dur
            if not is_chord:
                cur_pos += dur

    # Group chord notes onto the display line of their base note.
    display_lines = []
    for ev in raw_events:
        if ev["chord"] and display_lines and display_lines[-1]["voice"] == ev["voice"] \
                and display_lines[-1]["onset"] == ev["onset"]:
            dl = display_lines[-1]
            dl["pitches"].append(ev["pitch"])
            if ev["tie"] != dl["tie0"]:
                dl["extra_ties"].append((ev["pitch"], ev["tie"]))
            if ev["duration_raw"] != dl["duration_raw"]:
                dl["dur_mismatch"].append((ev["pitch"], ev["duration_raw"]))
        else:
            display_lines.append({
                "onset": ev["onset"],
                "voice": ev["voice"],
                "novoice": ev["novoice"],
                "grace": ev["grace"],
                "pitches": [ev["pitch"]],
                "type": ev["type"],
                "tmod": ev["tmod"],
                "tie0": ev["tie"],
                "extra_ties": [],
                "duration_raw": ev["duration_raw"],
                "dur_mismatch": [],
                "print_object": ev["print_object"],
            })

    expected = None
    if state["beats"] is not None and state["beat_type"]:
        expected = Fraction(state["beats"] * 4, state["beat_type"])

    voices_report = {}
    for v in sorted(voice_totals, key=voice_sort_key):
        total = voice_totals[v]
        if expected is None:
            status = "UNKNOWN(no time sig)"
            diff_s = ""
        else:
            diff = total - expected
            if diff == 0:
                status, diff_s = "OK", ""
            elif diff < 0:
                status, diff_s = "UNDERFULL", "-" + fmt_frac(-diff)
            else:
                status, diff_s = "OVERFULL", "+" + fmt_frac(diff)
        voices_report[v] = {
            "sum": fmt_frac(total),
            "expected": fmt_frac(expected) if expected is not None else None,
            "status": status,
            "diff": diff_s,
        }

    # measure-level status: OVERFULL if any voice overfull, else UNDERFULL if any voice
    # underfull, else OK (or UNKNOWN if no voices/no time sig at all).
    statuses = [vr["status"] for vr in voices_report.values()]
    if not statuses:
        measure_status = "NOEVENTS"
    elif any(s == "OVERFULL" for s in statuses):
        measure_status = "OVERFULL"
    elif any(s == "UNDERFULL" for s in statuses):
        measure_status = "UNDERFULL"
    elif any(s.startswith("UNKNOWN") for s in statuses):
        measure_status = "UNKNOWN"
    else:
        measure_status = "OK"

    return {
        "idx": idx,
        "number": number,
        "implicit": implicit,
        "width": width,
        "divisions": start_state_snapshot["divisions"],
        "time_start": (
            ("%s/%s" % (start_state_snapshot["beats"], start_state_snapshot["beat_type"]))
            if start_state_snapshot["beats"] else None
        ),
        "time_symbol_start": start_state_snapshot["symbol"],
        "key_start": start_state_snapshot["fifths"],
        "clef_start": (
            "%s/%s" % (start_state_snapshot["clef_sign"], start_state_snapshot["clef_line"])
            if start_state_snapshot["clef_sign"] else None
        ),
        "changes": changes,
        "display_lines": display_lines,
        "voices": voices_report,
        "measure_status": measure_status,
    }


def build_part_data(part_elem, pid, max_pages):
    state = {
        "divisions": None, "beats": None, "beat_type": None, "symbol": None,
        "fifths": None, "clef_sign": None, "clef_line": None,
    }
    page_system, breaks = derive_page_system(part_elem)
    measures = []
    for idx, m in enumerate(part_elem.findall("measure")):
        page, system = page_system[idx]
        if page > max_pages:
            break
        md = process_measure(m, idx, state)
        md["page"] = page
        md["system"] = system
        measures.append(md)
    return measures, breaks


def serialize_display_line(dl):
    onset_s = fmt_frac(dl["onset"])
    voice_s = "v%s" % dl["voice"]
    pitch_s = "+".join(dl["pitches"])
    fields = [voice_s, "@" + onset_s, pitch_s, dl["type"]]
    if dl["tmod"]:
        fields.append(dl["tmod"])
    if dl["grace"]:
        fields.append("grace")
    if dl["tie0"]:
        fields.append(dl["tie0"])
    for p, t in dl["extra_ties"]:
        fields.append("tie(%s)=%s" % (p, t.replace("tie=", "") if t else "none"))
    if dl["novoice"]:
        fields.append("novoice(defaulted=1)")
    if dl["print_object"] == "no":
        fields.append("hidden(print-object=no)")
    fields.append("d=%s" % (dl["duration_raw"] if dl["duration_raw"] is not None else "0"))
    for p, d in dl["dur_mismatch"]:
        fields.append("dur-mismatch(%s)=%s" % (p, d))
    return "v%-2s @%-6s %-14s %-14s" % (dl["voice"], onset_s, pitch_s, dl["type"]) + " " + \
           " ".join(f for f in fields[4:])


LEGEND = """\
Legend
------
idx   = measure index within the part (0-based, document order)
num   = <measure number="..."> attribute (can repeat; see manifest.md for duplicates)
impl  = implicit="yes" (pickup/anacrusis measure)
div   = <divisions> (ticks per quarter note) in force at the START of the measure
time  = time signature in force at the START of the measure (symbol in [] if given, e.g. [common] = C)
key   = key signature fifths in force at the START of the measure (-=flats, +=sharps, 0=C/Am)
clef  = clef sign/line in force at the START of the measure
CHANGE lines: attribute changes that happen AT or DURING this measure (onset given in quarter
  notes from the top of the measure), in the form  field: old->new  @onset
Event lines, one per onset (chord notes are merged onto one line, pitches joined with '+'):
  v<voice> @<onset>  <pitch(es)>  <type[.dots]>  [tuplet a:n]  [grace]  [tie=start|stop|...]
     [novoice(defaulted=1)] [hidden(print-object=no)] d=<raw duration in divisions>
  onset is in quarter-note units as an exact fraction (e.g. 1/4 = a 16th note's worth); it is
  measured from a cursor that resets to 0 at the top of every measure and is advanced by each
  non-chord/non-grace note or rest, moved directly by <backup>/<forward>, and left unchanged by
  <chord/> notes (which print on the same line as the note that started their chord) and by
  <grace/> notes (duration 0).
  pitch: step+alter+octave, e.g. Bb4, F#3, C5, Ebb3; R = rest; a full-measure hidden filler
  rest (part of a multi-measure rest, print-object="no") shows type "measure-rest".
  No part in this score uses a <staff> sub-element (all 4 parts are single-staff), so no
  staff field is printed.
VOICE TOTALS line per voice present in the measure:
  voice<N>: sum=<S> expected=<E> STATUS [+/-shortfall]
  STATUS is OK / UNDERFULL / OVERFULL, comparing the sum of that voice's non-chord/non-grace
  note+rest durations (in quarter notes) against the duration implied by the time signature in
  force at the start of the measure (beats * 4/beat-type). Implicit (pickup) measures are
  expected to be UNDERFULL relative to a full bar -- that is normal, not an error.
MEASURE STATUS (per part, printed in the measure header) is OVERFULL if any voice is OVERFULL,
  else UNDERFULL if any voice is UNDERFULL, else OK (NOEVENTS if the measure has no notes at all,
  UNKNOWN if no time signature has been established yet).
================================================================================
"""


def write_page(out_dir, xml_path, page_no, parts_data):
    txt_path = os.path.join(out_dir, "page-%d.txt" % page_no)
    json_path = os.path.join(out_dir, "page-%d.json" % page_no)

    # Build system -> measure idx list per page using P1 as reference (all parts agree; verified
    # separately by the caller / manifest).
    ref = parts_data["P1"]
    page_measures = [md for md in ref if md["page"] == page_no]
    systems = sorted(set(md["system"] for md in page_measures))

    lines = []
    lines.append("MusicXML dump -- %s" % xml_path)
    lines.append("PAGE %d" % page_no)
    lines.append(LEGEND)

    json_out = {"source": xml_path, "page": page_no, "systems": []}

    for sysno in systems:
        idxs = [md["idx"] for md in page_measures if md["system"] == sysno]
        numbers = [md["number"] for md in page_measures if md["system"] == sysno]
        lines.append("")
        lines.append("== System %d  (measure idx %d-%d, numbers %s) =="
                      % (sysno, idxs[0], idxs[-1], ",".join(numbers)))
        sys_json = {"system": sysno, "measure_indices": idxs, "measure_numbers": numbers, "measures": []}

        for i in idxs:
            lines.append("")
            header_bits = []
            p1md = next(md for md in parts_data["P1"] if md["idx"] == i)
            header_bits.append("idx=%d num=%s" % (i, p1md["number"]))
            if p1md["implicit"]:
                header_bits.append("implicit=%s" % p1md["implicit"])
            lines.append("-- " + " ".join(header_bits) + " " + "-" * max(0, 40 - len(" ".join(header_bits))))

            m_json = {"idx": i, "number": p1md["number"], "implicit": p1md["implicit"], "parts": {}}

            for pid in PART_ORDER:
                md = next((x for x in parts_data[pid] if x["idx"] == i), None)
                if md is None:
                    lines.append("  [%s] %s  -- NO SUCH MEASURE INDEX (part has fewer measures?) --"
                                  % (pid, PART_NAMES[pid]))
                    continue
                time_s = md["time_start"] or "?"
                if md["time_symbol_start"]:
                    time_s += "[%s]" % md["time_symbol_start"]
                lines.append("  [%s] %-9s div=%-3s time=%-10s key=%-4s clef=%-5s status=%s"
                              % (pid, PART_NAMES[pid], md["divisions"], time_s,
                                 md["key_start"], md["clef_start"], md["measure_status"]))
                if md["number"] != p1md["number"] or md["implicit"] != p1md["implicit"]:
                    lines.append("     ! number/implicit differs from P1: number=%s implicit=%s"
                                  % (md["number"], md["implicit"]))
                for onset_s, field, desc in md["changes"]:
                    lines.append("     CHANGE @%-6s %-14s %s" % (onset_s, field, desc))
                for dl in md["display_lines"]:
                    lines.append("    " + serialize_display_line(dl))
                if not md["display_lines"]:
                    lines.append("    (no notes/rests)")
                for v in sorted(md["voices"], key=voice_sort_key):
                    vr = md["voices"][v]
                    diffbit = (" " + vr["diff"]) if vr["diff"] else ""
                    lines.append("    voice%s: sum=%s expected=%s %s%s"
                                  % (v, vr["sum"], vr["expected"], vr["status"], diffbit))

                m_json["parts"][pid] = {
                    "divisions": md["divisions"],
                    "time_start": time_s,
                    "key_start": md["key_start"],
                    "clef_start": md["clef_start"],
                    "changes": [{"onset": o, "field": f, "desc": d} for o, f, d in md["changes"]],
                    "events": [
                        {
                            "onset": fmt_frac(dl["onset"]),
                            "voice": dl["voice"],
                            "novoice": dl["novoice"],
                            "grace": dl["grace"],
                            "pitches": dl["pitches"],
                            "type": dl["type"],
                            "time_modification": dl["tmod"],
                            "tie": dl["tie0"],
                            "duration": dl["duration_raw"],
                            "hidden": dl["print_object"] == "no",
                        }
                        for dl in md["display_lines"]
                    ],
                    "voices": md["voices"],
                    "measure_status": md["measure_status"],
                }
            sys_json["measures"].append(m_json)
        json_out["systems"].append(sys_json)

    with open(txt_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(json_path, "w") as f:
        json.dump(json_out, f, indent=1)
    return txt_path, json_path


def main():
    argv = sys.argv[1:]
    xml_path = DEFAULT_XML
    out_dir = None
    max_pages = 4
    positional = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--pages":
            max_pages = int(argv[i + 1])
            i += 2
            continue
        positional.append(a)
        i += 1
    if len(positional) >= 1:
        xml_path = positional[0]
    if len(positional) >= 2:
        out_dir = positional[1]
    if out_dir is None:
        out_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dump")

    os.makedirs(out_dir, exist_ok=True)

    tree = ET.parse(xml_path)
    root = tree.getroot()

    parts_data = {}
    all_breaks = {}
    for part in root.findall("part"):
        pid = part.get("id")
        if pid not in PART_ORDER:
            continue
        measures, breaks = build_part_data(part, pid, max_pages)
        parts_data[pid] = measures
        all_breaks[pid] = breaks

    # sanity: all parts must agree on break points (page/system boundaries)
    ref_breaks = all_breaks.get("P1")
    for pid in PART_ORDER:
        if all_breaks.get(pid) != ref_breaks:
            sys.stderr.write("WARNING: part %s print break points differ from P1!\n" % pid)

    max_page_found = max(md["page"] for md in parts_data["P1"])
    pages_to_emit = min(max_pages, max_page_found)

    written = []
    counts = {}  # pid -> {status: count}
    for page_no in range(1, pages_to_emit + 1):
        txt_path, json_path = write_page(out_dir, xml_path, page_no, parts_data)
        written.append((txt_path, json_path))

    for pid in PART_ORDER:
        counts[pid] = {}
        for md in parts_data[pid]:
            if md["page"] > pages_to_emit:
                continue
            counts[pid].setdefault(md["page"], {}).setdefault(md["measure_status"], 0)
            counts[pid][md["page"]][md["measure_status"]] += 1

    print("Wrote %d page(s) to %s" % (pages_to_emit, out_dir))
    for txt_path, json_path in written:
        print(" ", txt_path)
        print(" ", json_path)
    print()
    print("Per-page / per-part measure status counts:")
    for pid in PART_ORDER:
        for page_no in range(1, pages_to_emit + 1):
            c = counts[pid].get(page_no, {})
            print("  %s page%d: %s" % (pid, page_no, dict(sorted(c.items()))))


if __name__ == "__main__":
    main()
