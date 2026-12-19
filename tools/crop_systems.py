#!/usr/bin/env python3
"""
crop_systems.py -- detect system bands on rendered score pages (via detect_systems.py's
ink-projection logic) and crop each system out of the full-resolution PNG render, plus
left/right halves with ~15% horizontal overlap.

stdlib only for the detection math; shells out to ImageMagick `magick -crop` for the actual
pixel crop (fast, exact, and keeps this script from re-implementing PNG encoding).

Usage:
    python3 crop_systems.py <render_dir> <out_dir> <page>:<expected_systems> [<page>:<n> ...]

Example:
    python3 crop_systems.py SCRATCH/render SCRATCH/crops 1:3 2:4 3:4 4:4

For each page N with expected system count E, writes into <out_dir>/page-N/:
    system-K.png     full width, tight system band + ~60px margin top/bottom
    system-K-L.png   left half of system-K.png, extended to ~57.5% width (15% overlap with R)
    system-K-R.png   right half, same
and prints a manifest line per file: "page N system K y0 y1 crop_y0 crop_y1 width height path"
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from detect_systems import read_pgm, row_ink_counts, find_bands  # noqa: E402

MARGIN = 60
OVERLAP = 0.15


def detect_bands(pgm_path, expect):
    w, h, px = read_pgm(pgm_path)
    counts = row_ink_counts(w, h, px, 200)
    min_ink = max(3, int(0.002 * w))
    candidate_gaps = [60, 50, 40, 35, 30, 25, 20, 15, 12, 10, 8, 6, 5, 4, 3, 2, 1]
    bands, chosen_gap = None, None
    b = []
    for min_gap in candidate_gaps:
        b = find_bands(counts, min_ink, min_gap)
        b = [x for x in b if x[1] - x[0] >= 40]
        if expect is None or len(b) >= expect:
            bands, chosen_gap = b, min_gap
            break
    if bands is None:
        bands, chosen_gap = b, min_gap
    if expect is not None and len(bands) > expect:
        by_peak = sorted(bands, key=lambda bb: max(counts[bb[0]:bb[1] + 1]), reverse=True)
        bands = sorted(by_peak[:expect], key=lambda bb: bb[0])
    return w, h, bands, chosen_gap


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("command failed: %s\nstdout=%s\nstderr=%s" % (cmd, r.stdout, r.stderr))


def main():
    argv = sys.argv[1:]
    render_dir = argv[0]
    out_dir = argv[1]
    page_specs = []
    for a in argv[2:]:
        p, e = a.split(":")
        page_specs.append((int(p), int(e)))

    manifest_lines = []
    for page, expect in page_specs:
        png_path = os.path.join(render_dir, "page-%d.png" % page)
        pgm_path = os.path.join(render_dir, "page-%d.pgm" % page)
        if not os.path.exists(pgm_path):
            run(["magick", png_path, "-depth", "8", pgm_path])

        width, height, bands, chosen_gap = detect_bands(pgm_path, expect)
        sys.stderr.write("page %d: width=%d height=%d chosen_gap=%d bands=%s\n"
                          % (page, width, height, chosen_gap, bands))
        if len(bands) != expect:
            sys.stderr.write("  !! WARNING: expected %d systems, detected %d\n" % (expect, len(bands)))

        page_out_dir = os.path.join(out_dir, "page-%d" % page)
        os.makedirs(page_out_dir, exist_ok=True)

        for k, (y0, y1) in enumerate(bands, start=1):
            crop_y0 = max(0, y0 - MARGIN)
            crop_y1 = min(height - 1, y1 + MARGIN)
            ch = crop_y1 - crop_y0 + 1

            full_path = os.path.join(page_out_dir, "system-%d.png" % k)
            run(["magick", png_path, "-crop", "%dx%d+0+%d" % (width, ch, crop_y0),
                 "+repage", full_path])
            manifest_lines.append(
                "page=%d system=%d FULL y0=%d y1=%d crop_y0=%d crop_y1=%d w=%d h=%d path=%s"
                % (page, k, y0, y1, crop_y0, crop_y1, width, ch, full_path))

            half_w = int(round(width * (0.5 + OVERLAP / 2)))
            right_start = width - half_w  # = width*(0.5 - OVERLAP/2)

            left_path = os.path.join(page_out_dir, "system-%d-L.png" % k)
            run(["magick", png_path, "-crop", "%dx%d+0+%d" % (half_w, ch, crop_y0),
                 "+repage", left_path])
            manifest_lines.append(
                "page=%d system=%d LEFT  x0=0 x1=%d y0=%d y1=%d w=%d h=%d path=%s"
                % (page, k, half_w, y0, y1, half_w, ch, left_path))

            right_path = os.path.join(page_out_dir, "system-%d-R.png" % k)
            run(["magick", png_path, "-crop", "%dx%d+%d+%d" % (width - right_start, ch, right_start, crop_y0),
                 "+repage", right_path])
            manifest_lines.append(
                "page=%d system=%d RIGHT x0=%d x1=%d y0=%d y1=%d w=%d h=%d path=%s"
                % (page, k, right_start, width, y0, y1, width - right_start, ch, right_path))

    manifest_path = os.path.join(out_dir, "crop_manifest.txt")
    with open(manifest_path, "w") as f:
        f.write("\n".join(manifest_lines) + "\n")
    print("Wrote crop manifest:", manifest_path)
    print("%d files written" % (len(manifest_lines)))


if __name__ == "__main__":
    main()
