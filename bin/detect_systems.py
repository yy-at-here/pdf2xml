#!/usr/bin/env python3
"""
detect_systems.py -- detect the vertical extent of each musical "system" (a stacked group of
staves for all instruments, one line of music) on a rendered score page, using a pure-python
horizontal ink projection over a binary PGM (P5) dump of the page.

stdlib only. No PIL / numpy.

Usage:
    python3 detect_systems.py page.pgm [--expect N] [--threshold T]

Prints, one per line, "y0 y1 ink_peak" for each detected system band (tight bounding box around
the ink of that system, NOT including any margin -- margin is added by the caller).
"""
import sys


def read_pgm(path):
    with open(path, "rb") as f:
        data = f.read()
    assert data[:2] == b"P5", "expected binary PGM (P5)"
    pos = 2
    vals = []

    def skip_ws_comments(p):
        while True:
            while p < len(data) and data[p:p + 1].isspace():
                p += 1
            if data[p:p + 1] == b"#":
                while p < len(data) and data[p:p + 1] != b"\n":
                    p += 1
                continue
            break
        return p

    while len(vals) < 3:
        pos = skip_ws_comments(pos)
        start = pos
        while pos < len(data) and not data[pos:pos + 1].isspace():
            pos += 1
        vals.append(int(data[start:pos]))
    pos += 1  # single whitespace after maxval
    width, height, maxval = vals
    pixels = data[pos:pos + width * height]
    assert len(pixels) == width * height, "PGM pixel data length mismatch (%d != %d)" % (
        len(pixels), width * height)
    return width, height, pixels


def row_ink_counts(width, height, pixels, threshold):
    # fast dark-pixel count per row via bytes.translate (C-level) instead of a python loop
    table = bytes(1 if v < threshold else 0 for v in range(256))
    dark = pixels.translate(table)
    counts = [0] * height
    for y in range(height):
        row = dark[y * width:(y + 1) * width]
        counts[y] = sum(row)
    return counts


def find_bands(counts, min_ink, min_gap):
    """Return list of (y0, y1) inclusive bands where counts >= min_ink, merging bands
    separated by gaps smaller than min_gap rows of low ink."""
    height = len(counts)
    raw = []
    in_band = False
    start = 0
    for y in range(height):
        if counts[y] >= min_ink:
            if not in_band:
                in_band = True
                start = y
        else:
            if in_band:
                raw.append((start, y - 1))
                in_band = False
    if in_band:
        raw.append((start, height - 1))

    # merge bands separated by small gaps
    merged = []
    for b in raw:
        if merged and b[0] - merged[-1][1] - 1 < min_gap:
            merged[-1] = (merged[-1][0], b[1])
        else:
            merged.append(list(b))
    return [tuple(m) for m in merged]


def main():
    argv = sys.argv[1:]
    path = argv[0]
    expect = None
    threshold = 200
    for i, a in enumerate(argv):
        if a == "--expect":
            expect = int(argv[i + 1])
        if a == "--threshold":
            threshold = int(argv[i + 1])

    width, height, pixels = read_pgm(path)
    counts = row_ink_counts(width, height, pixels, threshold)
    maxcount = max(counts) if counts else 0

    # Step 1: raw ink bands. Search merge-gaps from large to small and stop at the largest gap
    # that already yields >= expect bands -- this groups a system's staves together with any
    # tempo/rehearsal text sitting directly above them (desirable -- we want that text in the
    # crop) without needlessly over-splitting when two adjacent systems happen to sit close
    # together (seen on one page of this score: ~5-row gap between systems 3 and 4).
    min_ink = max(3, int(0.002 * width))
    candidate_gaps = [60, 50, 40, 35, 30, 25, 20, 15, 12, 10, 8, 6, 5, 4, 3, 2, 1]
    bands = None
    chosen_gap = None
    for min_gap in candidate_gaps:
        b = find_bands(counts, min_ink, min_gap)
        b = [x for x in b if x[1] - x[0] >= 40]  # drop stray specks / thin text lines
        if expect is None or len(b) >= expect:
            bands, chosen_gap = b, min_gap
            break
    if bands is None:
        bands, chosen_gap = b, min_gap  # smallest gap tried still short of `expect`: best effort

    # Step 2: a real system band is dominated by near-full-width staff lines, so its peak ink
    # count is far higher than any title/footer/page-number text band. Select the `expect`
    # bands with the highest peak ink, then restore top-to-bottom order.
    if expect is not None and len(bands) > expect:
        by_peak = sorted(bands, key=lambda b: max(counts[b[0]:b[1] + 1]), reverse=True)
        bands = sorted(by_peak[:expect], key=lambda b: b[0])
    min_gap = chosen_gap

    sys.stderr.write("width=%d height=%d maxcount=%d min_ink=%d min_gap=%d n_bands=%d\n"
                      % (width, height, maxcount, min_ink, min_gap, len(bands)))
    for (y0, y1) in bands:
        peak = max(counts[y0:y1 + 1])
        print("%d %d %d" % (y0, y1, peak))


if __name__ == "__main__":
    main()
