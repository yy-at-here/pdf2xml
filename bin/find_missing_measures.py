#!/usr/bin/env python3
"""Report exactly which measures each part is missing, and why the parts disagree.

Audiveris numbers measures at score level, so when a part's number sequence skips
a value that other parts have, that part is genuinely missing that measure -- the
engine is telling us directly. That is more reliable than inferring the gaps by
aligning measure-width sequences, which cannot tell a merged measure from a split
one.

It separates three defects that all show up as "the parts disagree":

  missing   a measure other parts have -- the parts slip out of step from here on,
            so stacking them into chords compares unrelated bars
  merged    ~2x the declared meter in ONE part -- a barline was missed there
  meter     ~2x the declared meter in EVERY part -- the time signature is misread,
            the notes are fine

Usage: find_missing_measures.py output-450dpi-mvt1/korngold_quartet.musicxml
"""
import sys
import xml.etree.ElementTree as ET
from fractions import Fraction


def measure_duration(measure):
    """Furthest cursor position, honouring <backup> for multi-voice bars."""
    pos = end = Fraction(0)
    for el in measure:
        if el.tag == 'note':
            if el.find('chord') is not None or el.find('grace') is not None:
                continue
            d = el.findtext('duration')
            if d:
                pos += Fraction(int(d))
        elif el.tag in ('backup', 'forward'):
            d = el.findtext('duration')
            if d:
                pos += Fraction(int(d)) * (-1 if el.tag == 'backup' else 1)
        end = max(end, pos)
    return end


def scan(part):
    """{measure key: (width, duration ratio, has pitch)} for one part.

    A measure interrupted by a system break is emitted twice under the same
    number, so the key carries the occurrence index -- keying on the number alone
    would silently collapse those pairs and undercount every part.
    """
    out = {}
    seen = {}
    div = beats = bt = None
    for m in part.findall('measure'):
        a = m.find('attributes')
        if a is not None:
            if a.findtext('divisions'):
                div = int(a.findtext('divisions'))
            t = a.find('time')
            if t is not None and t.findtext('beats'):
                beats, bt = int(t.findtext('beats')), int(t.findtext('beat-type'))
        exp = Fraction(beats * 4, bt) * div if (div and beats) else None
        ratio = float(measure_duration(m) / exp) if exp else None
        num = m.get('number')
        seen[num] = seen.get(num, 0) + 1
        out[(num, seen[num])] = (float(m.get('width') or 0), ratio,
                                 m.find('note/pitch') is not None)
    return out


def layout(part):
    """{measure key: (page, system)} from the engraving breaks."""
    out, seen, page, system = {}, {}, 1, 1
    for i, m in enumerate(part.findall('measure')):
        pr = m.find('print')
        if pr is not None and i > 0:
            if pr.get('new-page') == 'yes':
                page, system = page + 1, system + 1
            elif pr.get('new-system') == 'yes':
                system += 1
        num = m.get('number')
        seen[num] = seen.get(num, 0) + 1
        out[(num, seen[num])] = (page, system)
    return out


def main(path):
    root = ET.parse(path).getroot()
    parts = root.findall('part')
    scans = {p.get('id'): scan(p) for p in parts}
    ids = list(scans)

    # Every key any part uses is a measure that exists on the page.
    all_nums = sorted({k for s in scans.values() for k in s},
                      key=lambda k: (int(k[0]) if k[0].lstrip('-').isdigit() else 1 << 30, k[1]))

    # Take page/system from the most complete part, so the reported location is
    # one part's consistent reckoning rather than a mix of several.
    ref = max(scans, key=lambda k: len(scans[k]))
    place = {}
    for p in parts:                       # fill gaps from the others
        if p.get('id') != ref:
            place.update(layout(p))
    place.update(layout(next(p for p in parts if p.get('id') == ref)))

    print(f"file   : {path}")
    print(f"parts  : " + ", ".join(f"{k}={len(v)}" for k, v in scans.items()))
    print(f"union of measure numbers: {len(all_nums)}\n")

    missing, merged, meter, phantom = [], [], [], []
    for n in all_nums:
        absent = [pid for pid in ids if n not in scans[pid]]
        if absent:
            missing.append((n, absent))
            continue
        ratios = {pid: scans[pid][n][1] for pid in ids}
        if all(r is not None and r >= 1.75 for r in ratios.values()):
            meter.append((n, ratios))
        else:
            big = [pid for pid, r in ratios.items() if r is not None and r >= 1.75]
            if big:
                merged.append((n, big))
        if not any(scans[pid][n][2] for pid in ids) and \
           all(scans[pid][n][0] < 60 for pid in ids):
            phantom.append((n, None))

    def show(title, rows, fmt):
        print(f"--- {title}: {len(rows)} ---")
        for key, info in rows[:40]:
            pg, sy = place.get(key, ('?', '?'))
            print(f"  page {pg:>2} system {sy:>2}  measure {key[0]:>4}  {fmt(info)}")
        print()

    show("MISSING measures (parts slip out of step here)", missing,
         lambda v: "absent from " + ", ".join(v))
    show("MERGED (missed barline in one part)", merged,
         lambda v: "double-length in " + ", ".join(v))
    show("METER misread (all parts agree, notes are fine)", meter,
         lambda v: "all parts ~" + ", ".join(f"{x:.2f}" for x in v.values()))
    show("PHANTOM slivers (courtesy time signature read as a measure)", phantom,
         lambda v: "no pitched note, hairline width")

    print(f"Measures where the parts are NOT interchangeable: {len(missing) + len(merged)}")
    if missing:
        key = missing[0][0]
        print(f"Alignment first breaks at measure {key[0]} "
              f"(page {place.get(key, ('?',))[0]}).")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1
                  else 'output-450dpi-mvt1/korngold_quartet.musicxml'))
