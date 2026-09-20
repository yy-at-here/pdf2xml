#!/usr/bin/env python3
"""Check whether the parts of a score can be stacked into chords.

Audiveris numbers measures at score level, so measure number N is the same music
in every part and the parts do NOT drift apart, even when they end up with
different measure counts. A part with fewer measures has holes -- specific
numbers for which it emitted no measure at all -- not an accumulating offset.

That distinction decides how bad the output is for harmonic analysis:

  holes          one voice is absent from that bar. The chord there is incomplete,
                 but the bars being compared are still the right ones.
  real drift     measure N means different music in different parts, so every
                 chord after the first slip is nonsense. Detected here by
                 checking that the parts agree on the numbering itself.

Comparing measure COUNTS, or walking the parts by position, reports drift that is
not there -- the counts differ purely because of holes.

Usage: check_alignment.py 'output/*.musicxml'
"""
import sys
import glob
import xml.etree.ElementTree as ET
from collections import Counter


def numbers(part):
    return [m.get('number') for m in part.findall('measure')]


def analyse(path):
    root = ET.parse(path).getroot()
    parts = root.findall('part')
    seqs = {p.get('id'): numbers(p) for p in parts}
    sets = {pid: set(ns) for pid, ns in seqs.items()}
    union = set().union(*sets.values())

    def as_int(n):
        return int(n) if n.lstrip('-').isdigit() else 0

    lo, hi = min(map(as_int, union)), max(map(as_int, union))

    print(f"\n=== {path.split('/')[-1]} ===")
    print(f"  measure numbers   : {lo}-{hi} ({len(union)} distinct)")
    print(f"  measures per part : " + ", ".join(f"{k}={len(v)}" for k, v in seqs.items()))

    # Drift would show as the parts disagreeing about the highest number, or
    # about the order of numbers. Holes alone leave both intact.
    ends = {pid: max(map(as_int, ns)) for pid, ns in seqs.items()}
    ordered = all(list(map(as_int, ns)) == sorted(map(as_int, ns)) for ns in seqs.values())
    if len(set(ends.values())) == 1 and ordered:
        print(f"  numbering         : consistent — measure N is the same bar in every part")
        drift = False
    else:
        print(f"  numbering         : INCONSISTENT — last measure differs per part {ends}")
        drift = True

    holes = {pid: sorted(union - s, key=as_int) for pid, s in sets.items()}
    total_holes = sum(len(v) for v in holes.values())
    slots = len(union) * len(parts)
    print(f"  holes             : {total_holes} of {slots} part-measures "
          f"({100 * total_holes / slots:.1f}%) — a voice missing from that bar")
    for pid, v in holes.items():
        if v:
            shown = ", ".join(v[:12]) + (" ..." if len(v) > 12 else "")
            print(f"      {pid} missing {len(v):>3}: {shown}")

    # Bars where so much is missing there is no chord left to analyse.
    dead = [n for n in sorted(union, key=as_int)
            if sum(1 for pid in sets if n in sets[pid]) <= 1]
    if dead:
        print(f"  bars with <=1 part present: {len(dead)} -> {dead[:12]}")

    dup = {pid: [n for n, c in Counter(ns).items() if c > 1] for pid, ns in seqs.items()}
    shared = set.intersection(*[set(v) for v in dup.values()]) if dup else set()
    if shared:
        print(f"  numbers appearing twice in every part (Audiveris emits a second "
              f"measure under the same number after an unreadable multi-measure "
              f"rest): {sorted(shared, key=as_int)}")

    # OpenSheetMusicDisplay -- and therefore tonaly -- walks each part's measure
    # list by index and never matches on the number attribute, and it stops the
    # whole read as soon as any one part runs out. So the parts must agree on the
    # measure sequence position by position, not merely on its contents.
    ref = seqs[next(iter(seqs))]
    positional = all(v == ref for v in seqs.values())
    if positional:
        print("  positional (OSMD)  : OK — identical measure sequence in every part")
    else:
        first = min((i for v in seqs.values() for i, (a, b) in enumerate(zip(ref, v)) if a != b),
                    default=None)
        print(f"  positional (OSMD)  : BROKEN — sequences diverge at index {first}; "
              f"OSMD would misalign the parts from there and truncate the score to "
              f"{min(len(v) for v in seqs.values())} measures")
    return drift, total_holes / slots


pattern = sys.argv[1] if len(sys.argv) > 1 else 'output/*.musicxml'
results = [analyse(p) for p in sorted(glob.glob(pattern))]
if results:
    if any(d for d, _ in results):
        print("\nAt least one movement has inconsistent numbering — investigate before use.")
    else:
        worst = max(r for _, r in results)
        print(f"\nNumbering consistent everywhere; worst hole rate {100 * worst:.1f}%. "
              f"Select ranges by measure NUMBER, not by index.")
