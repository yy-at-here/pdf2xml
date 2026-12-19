#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/crops.py -- crop cell/stack/system/page images out of a sheet's BINARY.png.

Python 3.8 / stdlib for all geometry; shells out to ImageMagick ``magick`` (see
tools/crop_systems.py for the precedent) for the actual pixel work. No PIL.

Two output trees per run (review-tool.md §6, §4.1):

- ``crops/ai/``  full-resolution, lossless PNG crops for the AI reviewer:
  ``cell-{idx:04d}-{part}.png``, ``stack-{idx:04d}.png``, ``system-{sheet}-{system}.png``.
- ``crops/ui/``  grayscale, antialiased-downscaled WebP (q=75) for the browser UI: the same
  three plus ``page-{sheet}.webp`` (the whole page, no crop).

All margins are expressed in **interline units** (il = staff-line spacing) so the crops look
the same regardless of the source DPI:

- cell:   x = stack.left-0.7il .. stack.right+0.7il, y = that part's own
          staff.y_top-3il .. staff.y_bottom+3il (il = that part's own interline)
- stack:  x = stack.left-0.7il .. stack.right+0.7il (il = system's average interline),
          y = topmost part's y_top-3il .. bottommost part's y_bottom+3il (il = each of those
          two parts' own interline)
- system: x = min(part.left)-1.5il .. max(part.right)+1.5il, y = topmost part's
          y_top-5il .. bottommost part's y_bottom+4.5il (il = system average interline for x,
          each boundary part's own interline for y -- same convention as the stack crop)

Every bbox is clipped to the page image (0..width, 0..height) before cropping. The exact
formulas are also written out in docs/specs/review-data-cells.md.

Usage (library only -- no CLI; called from bin/review_prepare.py)::

    from review.crops import cell_bbox, stack_bbox, system_bbox, clip_bbox, generate_crops
"""

import os
import shutil
import subprocess
import time

CELL_X_MARGIN_IL = 0.7
CELL_Y_MARGIN_IL = 3.0
STACK_X_MARGIN_IL = 0.7
STACK_Y_MARGIN_IL = 3.0
SYSTEM_X_MARGIN_IL = 1.5
SYSTEM_Y_TOP_MARGIN_IL = 5.0
SYSTEM_Y_BOTTOM_MARGIN_IL = 4.5

UI_SYSTEM_WIDTH = 1800
UI_PAGE_WIDTH = 1100
UI_CELL_STACK_SCALE = 0.5
UI_QUALITY = 75


def clip_bbox(x0, y0, x1, y1, page_w, page_h):
    """Clip an (x0,y0)-(x1,y1) box (x1/y1 exclusive-ish, i.e. right/bottom edge) to the page.

    Returns an (x, y, w, h) int tuple ready for ``-crop WxH+X+Y``. Coordinates are rounded
    to the nearest int; if the box collapses to <=0 size after clipping/rounding, w/h are
    clamped to at least 1px so magick never receives a degenerate crop.
    """
    x0 = max(0, min(page_w, x0))
    y0 = max(0, min(page_h, y0))
    x1 = max(0, min(page_w, x1))
    y1 = max(0, min(page_h, y1))
    xi, yi = int(round(x0)), int(round(y0))
    x1i, y1i = int(round(x1)), int(round(y1))
    w = max(1, x1i - xi)
    h = max(1, y1i - yi)
    return xi, yi, w, h


def cell_bbox(stack, staff, page_w, page_h):
    """Bbox of a single (part, idx) cell -- one part's staff at one stack's x range."""
    il = staff.interline
    x0 = stack.left - CELL_X_MARGIN_IL * il
    x1 = stack.right + CELL_X_MARGIN_IL * il
    y0 = staff.y_top - CELL_Y_MARGIN_IL * il
    y1 = staff.y_bottom + CELL_Y_MARGIN_IL * il
    return clip_bbox(x0, y0, x1, y1, page_w, page_h)


def stack_bbox(stack, system, page_w, page_h):
    """Bbox of a whole stack (idx): all parts, at this stack's x range."""
    staves = list(system.parts.values())
    il_avg = system.avg_interline()
    top_staff = min(staves, key=lambda s: s.y_top)
    bottom_staff = max(staves, key=lambda s: s.y_bottom)
    x0 = stack.left - STACK_X_MARGIN_IL * il_avg
    x1 = stack.right + STACK_X_MARGIN_IL * il_avg
    y0 = top_staff.y_top - STACK_Y_MARGIN_IL * top_staff.interline
    y1 = bottom_staff.y_bottom + STACK_Y_MARGIN_IL * bottom_staff.interline
    return clip_bbox(x0, y0, x1, y1, page_w, page_h)


def system_bbox(system, page_w, page_h):
    """Bbox of a whole system: union of every part's staff, plus margin."""
    staves = list(system.parts.values())
    il_avg = system.avg_interline()
    left = min(s.left for s in staves)
    right = max(s.right for s in staves)
    top_staff = min(staves, key=lambda s: s.y_top)
    bottom_staff = max(staves, key=lambda s: s.y_bottom)
    x0 = left - SYSTEM_X_MARGIN_IL * il_avg
    x1 = right + SYSTEM_X_MARGIN_IL * il_avg
    y0 = top_staff.y_top - SYSTEM_Y_TOP_MARGIN_IL * top_staff.interline
    y1 = bottom_staff.y_bottom + SYSTEM_Y_BOTTOM_MARGIN_IL * bottom_staff.interline
    return clip_bbox(x0, y0, x1, y1, page_w, page_h)


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("command failed: %s\nstdout=%s\nstderr=%s"
                            % (cmd, r.stdout, r.stderr))


def _ai_branch(bbox, out_path):
    x, y, w, h = bbox
    return ["(", "-clone", "0", "-crop", "%dx%d+%d+%d" % (w, h, x, y), "+repage",
            "-write", out_path, "+delete", ")"]


def _ui_branch(bbox, out_path, resize_spec):
    x, y, w, h = bbox
    return ["(", "-clone", "0", "-crop", "%dx%d+%d+%d" % (w, h, x, y), "+repage",
            "-colorspace", "Gray", "-filter", "Lanczos", "-resize", resize_spec,
            "-quality", str(UI_QUALITY), "-write", out_path, "+delete", ")"]


def _ui_page_branch(out_path, page_w):
    return ["(", "-clone", "0", "-colorspace", "Gray", "-filter", "Lanczos",
            "-resize", "%dx" % UI_PAGE_WIDTH, "-quality", str(UI_QUALITY),
            "-write", out_path, "+delete", ")"]


def _cell_paths(idx, part_id, ai_dir, ui_dir):
    name = "cell-%04d-%s" % (idx, part_id)
    return os.path.join(ai_dir, name + ".png"), os.path.join(ui_dir, name + ".webp")


def _stack_paths(idx, ai_dir, ui_dir):
    name = "stack-%04d" % idx
    return os.path.join(ai_dir, name + ".png"), os.path.join(ui_dir, name + ".webp")


def _system_paths(sheet, system_id, ai_dir, ui_dir):
    name = "system-%d-%d" % (sheet, system_id)
    return os.path.join(ai_dir, name + ".png"), os.path.join(ui_dir, name + ".webp")


def _page_path(sheet, ui_dir):
    return os.path.join(ui_dir, "page-%d.webp" % sheet)


#: ImageMagick 7 の ``magick``。``REVIEW_MAGICK_BIN`` > PATH 上の ``magick`` > /usr/local/bin/magick。
MAGICK_BIN = (os.environ.get("REVIEW_MAGICK_BIN") or shutil.which("magick")
              or "/usr/local/bin/magick")


def generate_crops(omr_book, mapping_result, out_dir, force=False, magick_bin=MAGICK_BIN):
    """Generate every cell/stack/system/page crop for the sheets in ``mapping_result``.

    Batches every crop for one sheet into two ``magick`` invocations (one for
    crops/ai/*.png, one for crops/ui/*.webp), each using ``-clone 0 ... -write ... +delete``
    branches so the source BINARY.png is decoded from the zip and read by magick only once
    per sheet per output kind, regardless of how many crops that sheet needs.

    Returns a stats dict: {"written": int, "skipped": int, "sheets": int, "seconds": float}.
    """
    t0 = time.time()

    ai_dir = os.path.join(out_dir, "crops", "ai")
    ui_dir = os.path.join(out_dir, "crops", "ui")
    os.makedirs(ai_dir, exist_ok=True)
    os.makedirs(ui_dir, exist_ok=True)

    # idx -> MappedStack, and idx -> (sheet, system) lookup
    by_idx = {ms.idx: ms for ms in mapping_result.stacks}
    part_ids = mapping_result.part_ids

    written = 0
    skipped = 0
    sheets_done = 0

    sheets_seen = sorted(set(ms.sheet for ms in mapping_result.stacks))
    for sheet_no in sheets_seen:
        page_w, page_h = omr_book.picture_size(sheet_no)
        systems = omr_book.systems(sheet_no)
        systems_by_id = {s.id: s for s in systems}

        ai_branches = []
        ui_branches = []

        def _want(path, branches_list, branch):
            nonlocal written, skipped
            if force or not os.path.exists(path):
                branches_list.append(branch)
                written += 1
            else:
                skipped += 1

        # system crops (one per system on this sheet)
        for system in systems:
            bbox = system_bbox(system, page_w, page_h)
            ai_path, ui_path = _system_paths(sheet_no, system.id, ai_dir, ui_dir)
            _want(ai_path, ai_branches, (bbox, ai_path))
            _want(ui_path, ui_branches, (bbox, ui_path, "%dx" % UI_SYSTEM_WIDTH))

        # page crop (ui only -- the whole page, no crop, just downscaled)
        page_ui_path = _page_path(sheet_no, ui_dir)
        _want(page_ui_path, ui_branches, (None, page_ui_path, None))

        # stack + cell crops, for every idx mapped to this sheet
        for idx, ms in sorted(by_idx.items()):
            if ms.sheet != sheet_no:
                continue
            system = systems_by_id[ms.system]
            stack = next(s for s in system.stacks if s.id == ms.stack_id and s.is_real())

            sbbox = stack_bbox(stack, system, page_w, page_h)
            s_ai, s_ui = _stack_paths(idx, ai_dir, ui_dir)
            _want(s_ai, ai_branches, (sbbox, s_ai))
            _want(s_ui, ui_branches,
                  (sbbox, s_ui, "%d%%" % int(UI_CELL_STACK_SCALE * 100)))

            for pid in part_ids:
                staff = system.parts[pid]
                cbbox = cell_bbox(stack, staff, page_w, page_h)
                c_ai, c_ui = _cell_paths(idx, pid, ai_dir, ui_dir)
                _want(c_ai, ai_branches, (cbbox, c_ai))
                _want(c_ui, ui_branches,
                      (cbbox, c_ui, "%d%%" % int(UI_CELL_STACK_SCALE * 100)))

        # translate the queued (bbox, path[, resize_spec]) tuples into magick branch tokens
        ai_tokens = []
        for bbox, path in ai_branches:
            ai_tokens += _ai_branch(bbox, path)
        ui_tokens = []
        for item in ui_branches:
            bbox, path, resize_spec = item
            if bbox is None:
                ui_tokens += _ui_page_branch(path, page_w)
            else:
                ui_tokens += _ui_branch(bbox, path, resize_spec)

        if not ai_tokens and not ui_tokens:
            sheets_done += 1
            continue

        png_bytes = omr_book.binary_png_bytes(sheet_no)
        tmp_png = os.path.join(out_dir, "crops", ".sheet-%d-BINARY.png" % sheet_no)
        with open(tmp_png, "wb") as f:
            f.write(png_bytes)
        try:
            if ai_tokens:
                _run([magick_bin, tmp_png] + ai_tokens + ["null:"])
            if ui_tokens:
                _run([magick_bin, tmp_png] + ui_tokens + ["null:"])
        finally:
            os.remove(tmp_png)
        sheets_done += 1

    return {"written": written, "skipped": skipped, "sheets": sheets_done,
            "seconds": time.time() - t0}
