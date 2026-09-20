#!/usr/bin/env python3
"""Locate where the parts of a score disagree about measure boundaries.

All parts of a system are engraved on the same page with the same barlines, so
every part should show the same sequence of measure widths. Where Audiveris
misses a barline, two measures merge in that one part and its width sequence
loses an entry -- which is why measure N stops meaning the same music in every
part, and why stacking the parts to read a chord silently compares unrelated bars.

This aligns each part against the part with the most measures and reports the
mismatches by page and system, so they can be corrected in the Audiveris GUI
instead of hunted for by eye.

Usage: find_barline_errors.py output-450dpi-mvt1/korngold_quartet.musicxml
"""
import sys
import difflib
import xml.etree.ElementTree as ET


def widths(part):
    return [round(float(m.get('width') or 0) / 8) for m in part.findall('measure')]


def layout(part):
    """(page, system) for each measure index, derived from the print breaks."""
    out = []
    page = system = 1
    for i, m in enumerate(part.findall('measure')):
        pr = m.find('print')
        if pr is not None and i > 0:
            if pr.get('new-page') == 'yes':
                page += 1
                system += 1
            elif pr.get('new-system') == 'yes':
                system += 1
        out.append((page, system))
    return out


def main(path):
    root = ET.parse(path).getroot()
    parts = root.findall('part')
    seqs = {p.get('id'): widths(p) for p in parts}

    ref_id = max(seqs, key=lambda k: len(seqs[k]))
    ref = seqs[ref_id]
    ref_part = next(p for p in parts if p.get('id') == ref_id)
    ref_layout = layout(ref_part)
    ref_numbers = [m.get('number') for m in ref_part.findall('measure')]

    print(f"file      : {path}")
    print(f"reference : {ref_id} ({len(ref)} measures — the most of any part)")
    print(f"counts    : " + ", ".join(f"{k}={len(v)}" for k, v in seqs.items()))
    print()

    # Collect, per reference measure, which parts appear to be missing a barline.
    missing = {}
    for pid, seq in seqs.items():
        if pid == ref_id:
            continue
        sm = difflib.SequenceMatcher(None, ref, seq, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ('delete', 'replace') and (i2 - i1) > (j2 - j1):
                for i in range(i1, i2):
                    missing.setdefault(i, []).append(pid)

    if not missing:
        print("All parts agree on measure boundaries.")
        return 0

    print(f"{len(missing)} places where at least one part has fewer measures than {ref_id}:\n")
    print(f"{'page':>4} {'system':>7} {'ref measure':>12}  parts likely missing a barline")
    for i in sorted(missing):
        page, system = ref_layout[i]
        print(f"{page:>4} {system:>7} {ref_numbers[i]:>12}  {', '.join(sorted(missing[i]))}")

    pages = sorted({ref_layout[i][0] for i in missing})
    print(f"\nAffected pages: {pages}")
    print("Fix by adding the missing barline on that staff in the Audiveris GUI, then re-export.")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else 'output/korngold_quartet.mvt1.musicxml'))
