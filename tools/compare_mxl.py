#!/usr/bin/env python3
"""Compare two MusicXML (score-partwise) files measure-by-measure, part-by-part.

For each part and each measure index (0-based) up to a limit, build the ordered
sequence of note/rest events -- (onset, pitch, duration, type, tuplet), all
expressed in quarter-note units (via Fraction, normalized by the prevailing
<divisions>) so that files with different <divisions> values remain comparable.
Report how many of the compared measures are identical vs different, and list
the differing (part, measure-index) pairs.

Stdlib only (xml.etree, fractions, sys, argparse, zipfile for .mxl support).

Usage:
    python3 compare_mxl.py REF.musicxml TEST.musicxml [--measures 62]
    python3 compare_mxl.py REF.mxl TEST.mxl [--measures 62]
"""
import argparse
import sys
import zipfile
from fractions import Fraction
from xml.etree import ElementTree as ET


def load_root(path):
    """Return the root <score-partwise> Element, transparently unzipping .mxl."""
    if path.endswith(".mxl"):
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if not n.startswith("META-INF/") and n.endswith(".xml")]
            if not names:
                raise SystemExit(f"No MusicXML found inside {path}")
            data = zf.read(names[0])
        return ET.fromstring(data)
    return ET.parse(path).getroot()


def note_pitch(note_el):
    """Reduce a <note> to a hashable pitch descriptor."""
    if note_el.find("rest") is not None:
        return ("rest",)
    pitch_el = note_el.find("pitch")
    if pitch_el is not None:
        step = pitch_el.findtext("step")
        alter = pitch_el.findtext("alter")
        octave = pitch_el.findtext("octave")
        alter_v = Fraction(alter) if alter is not None else Fraction(0)
        return ("pitch", step, alter_v, octave)
    unpitched_el = note_el.find("unpitched")
    if unpitched_el is not None:
        step = unpitched_el.findtext("display-step")
        octave = unpitched_el.findtext("display-octave")
        return ("unpitched", step, octave)
    return ("unknown",)


def note_tuplet(note_el):
    tm = note_el.find("time-modification")
    if tm is None:
        return None
    actual = tm.findtext("actual-notes")
    normal = tm.findtext("normal-notes")
    return (actual, normal)


def measure_events(measure_el, divisions):
    """Return (events, divisions) for one <measure> element.

    events: list of (onset, pitch, duration, type, tuplet) in Fraction quarter-note
    units. divisions: the divisions value in effect at the END of the measure
    (carried forward to the next measure, since <attributes><divisions> need not
    repeat every measure).
    """
    events = []
    position = Fraction(0)
    prev_duration = Fraction(0)

    for el in measure_el:
        tag = el.tag
        if tag == "attributes":
            div_text = el.findtext("divisions")
            if div_text is not None:
                divisions = Fraction(div_text)
        elif tag == "backup":
            dur = el.findtext("duration")
            if dur is not None and divisions:
                position -= Fraction(dur) / divisions
        elif tag == "forward":
            dur = el.findtext("duration")
            if dur is not None and divisions:
                position += Fraction(dur) / divisions
        elif tag == "note":
            is_grace = el.find("grace") is not None
            is_chord = el.find("chord") is not None
            dur_text = el.findtext("duration")
            dur = (Fraction(dur_text) / divisions) if (dur_text is not None and divisions) else Fraction(0)

            if is_grace:
                # Grace notes carry no duration and do not move the cursor.
                onset = position
                events.append((onset, note_pitch(el), Fraction(0), el.findtext("type"), note_tuplet(el)))
                continue

            if is_chord:
                # Sounds together with the previous (non-chord) note: roll back
                # the cursor by that note's duration, then re-advance by this one.
                position -= prev_duration

            onset = position
            events.append((onset, note_pitch(el), dur, el.findtext("type"), note_tuplet(el)))
            position += dur
            prev_duration = dur

    return events, divisions


def collect_parts(root, measure_limit):
    """Return {part_id: [ (measure_number_attr, events) for first N measures ]}."""
    parts = {}
    part_list_order = []
    for part_el in root.findall("part"):
        pid = part_el.get("id")
        part_list_order.append(pid)
        divisions = Fraction(1)
        measures = []
        for i, measure_el in enumerate(part_el.findall("measure")):
            if i >= measure_limit:
                break
            events, divisions = measure_events(measure_el, divisions)
            measures.append((measure_el.get("number"), events))
        parts[pid] = measures
    return parts, part_list_order


def part_names(root):
    names = {}
    for sp in root.findall("part-list/score-part"):
        names[sp.get("id")] = sp.findtext("part-name") or ""
    return names


def compare(ref_path, test_path, measure_limit):
    ref_root = load_root(ref_path)
    test_root = load_root(test_path)

    ref_parts, ref_order = collect_parts(ref_root, measure_limit)
    test_parts, test_order = collect_parts(test_root, measure_limit)
    names = part_names(ref_root) or part_names(test_root)

    print(f"REF:  {ref_path}  ({len(ref_order)} parts: {ref_order})")
    print(f"TEST: {test_path}  ({len(test_order)} parts: {test_order})")
    print(f"Comparing first {measure_limit} measures per part.\n")

    if ref_order != test_order:
        print(f"WARNING: part id lists differ: ref={ref_order} test={test_order}")

    common_ids = [pid for pid in ref_order if pid in test_parts]

    total = 0
    identical = 0
    different = []
    missing = []

    for pid in common_ids:
        ref_measures = ref_parts[pid]
        test_measures = test_parts[pid]
        n = min(len(ref_measures), len(test_measures))
        if len(ref_measures) != len(test_measures):
            missing.append((pid, len(ref_measures), len(test_measures)))

        for idx in range(n):
            ref_num, ref_events = ref_measures[idx]
            test_num, test_events = test_measures[idx]
            total += 1
            if ref_events == test_events:
                identical += 1
            else:
                different.append((pid, names.get(pid, ""), idx, ref_num, test_num))

    print(f"Measures compared: {total}")
    print(f"Identical:         {identical}")
    print(f"Different:         {len(different)}")

    if missing:
        print("\nParts with unequal measure counts (within the first "
              f"{measure_limit}):")
        for pid, rc, tc in missing:
            print(f"  part {pid}: ref has {rc} measures, test has {tc} measures")

    if different:
        print("\nDiffering (part, measure-index) pairs "
              "[measure-index is 0-based within the compared range]:")
        for pid, name, idx, ref_num, test_num in different:
            label = f"{pid} ({name})" if name else pid
            print(f"  part={label}  idx={idx}  ref-number={ref_num}  test-number={test_num}")

    return total, identical, different


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ref")
    ap.add_argument("test")
    ap.add_argument("--measures", type=int, default=62,
                     help="Number of measures per part to compare (default: 62, "
                          "i.e. pages 1-4 of korngold_quartet.pdf).")
    args = ap.parse_args()

    compare(args.ref, args.test, args.measures)


if __name__ == "__main__":
    main()
