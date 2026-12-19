#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_prepare.py -- build runs/<book>/<run>/{manifest.json,cells.json,crops/,phase1/}.

Python 3.8 / stdlib only (PIL-free; image work is delegated to ImageMagick `magick`, see
review/crops.py). Implements M0-A of docs/specs/review-tool.md: reads an Audiveris .omr
project (review/omr.py), matches its stacks to MusicXML measure idx
(review/mapping.py), crops cell/stack/system/page images (review/crops.py), and
writes manifest.json + cells.json (schema: docs/specs/review-data-cells.md). If
review/score.py is importable, also enriches every cell with its CellContent/hash/fill
status and runs the phase-1 rule checks (review/checks.py) into phase1/marks.json.

Usage::

    python3 bin/review_prepare.py \\
        --omr output-run3-p1-4/korngold_quartet.omr \\
        --musicxml output-run3-p1-4/korngold_quartet.musicxml \\
        --out runs/korngold_quartet/p1-4 \\
        [--sheets 1-4] [--force]

Re-running with the same inputs overwrites manifest.json/cells.json/phase1/marks.json with
the same content (idempotent) and skips crops that already exist (pass --force to redo them).
Any non-"rule" marks already present in phase1/marks.json (ai/ai+rule/hint) are preserved.
"""

import argparse
import datetime
import json
import os
import sys

_BIN_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_BIN_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)  # the review/ package lives at the repo root

from review import crops  # noqa: E402
from review.mapping import build_mapping, read_musicxml_layout  # noqa: E402
from review.omr import OmrBook, parse_sheet_spec, sha256_file  # noqa: E402

try:
    from review.score import Score
except ImportError:
    Score = None

try:
    from review.checks import phase1_checks, write_rule_marks
except ImportError:
    phase1_checks = None
    write_rule_marks = None

TOOL_VERSION = "0.1"

# MusicXML <part-name> is "Voice" for all 4 parts in this OMR output -- not useful for a UI.
# Use the same fixed display names tools/dump_mxl.py already established for this project.
PART_NAMES = {"P1": "Violin 1", "P2": "Violin 2", "P3": "Viola", "P4": "Cello"}


def _bbox_dict(x, y, w, h):
    return {"x": int(round(x)), "y": int(round(y)), "w": int(round(w)), "h": int(round(h))}


def _pct(inner, outer):
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    if ow <= 0 or oh <= 0:
        return {"l": 0.0, "t": 0.0, "w": 0.0, "h": 0.0}
    return {
        "l": round((ix - ox) / ow * 100.0, 2),
        "t": round((iy - oy) / oh * 100.0, 2),
        "w": round(iw / ow * 100.0, 2),
        "h": round(ih / oh * 100.0, 2),
    }


def _write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.write("\n")
    os.replace(tmp, path)


def _resolve_system_stack(book, ms):
    system = next(s for s in book.systems(ms.sheet) if s.id == ms.system)
    stack = next(s for s in system.stacks if s.id == ms.stack_id and s.is_real())
    return system, stack


def build_cells_and_stacks(book, mapping_result, score, xml_layouts, out_dir):
    part_ids = mapping_result.part_ids
    cells = {}
    stacks_json = {}

    # cache per-system crop bbox (system_bbox is the same for every idx in that system)
    system_bbox_cache = {}

    for ms in mapping_result.stacks:
        page_w, page_h = book.picture_size(ms.sheet)
        system, stack = _resolve_system_stack(book, ms)

        key = (ms.sheet, ms.system)
        if key not in system_bbox_cache:
            system_bbox_cache[key] = crops.system_bbox(system, page_w, page_h)
        sys_bbox = system_bbox_cache[key]
        page_bbox = (0, 0, page_w, page_h)

        staves = [system.parts[pid] for pid in part_ids]
        stack_y0 = min(s.y_top for s in staves)
        stack_y1 = max(s.y_bottom for s in staves)
        stack_content = (stack.left, stack_y0, stack.right - stack.left, stack_y1 - stack_y0)

        stacks_json[str(ms.idx)] = {
            "sheet": ms.sheet, "system": ms.system,
            "left": stack.left, "right": stack.right, "special": stack.special,
            "omrExpected": stack.expected, "omrDuration": stack.duration,
            "omrExcess": stack.excess, "abnormalParts": list(ms.abnormal_parts),
            "bbox": _bbox_dict(*stack_content),
            "pctOfSystem": _pct(stack_content, sys_bbox),
            "pctOfPage": _pct(stack_content, page_bbox),
            "crops": {
                "ai": "crops/ai/stack-%04d.png" % ms.idx,
                "ui": "crops/ui/stack-%04d.webp" % ms.idx,
            },
        }

        for pid in part_ids:
            staff = system.parts[pid]
            content_bbox = (stack.left, staff.y_top, stack.right - stack.left,
                             staff.y_bottom - staff.y_top)
            staff_lines = [
                {"yLeft": round(yl, 1), "yRight": round(yr, 1)}
                for (yl, yr) in staff.staff_lines_range(stack.left, stack.right)
            ]

            xml_measure = xml_layouts[pid].measures[ms.idx] if ms.idx < len(
                xml_layouts[pid].measures) else None
            number = xml_measure["number"] if xml_measure else None
            implicit = xml_measure["implicit"] if xml_measure else None

            entry = {
                "idx": ms.idx, "part": pid, "number": number, "implicit": implicit,
                "sheet": ms.sheet, "system": ms.system,
                "bbox": _bbox_dict(*content_bbox),
                "pctOfSystem": _pct(content_bbox, sys_bbox),
                "pctOfPage": _pct(content_bbox, page_bbox),
                "staffLines": staff_lines,
                "crops": {
                    "ai": "crops/ai/cell-%04d-%s.png" % (ms.idx, pid),
                    "ui": "crops/ui/cell-%04d-%s.webp" % (ms.idx, pid),
                },
                "hash": None, "status": None, "expected": None, "actual": None,
                "content": None,
            }
            if score is not None and ms.idx < score.measure_count(pid):
                entry["hash"] = score.cell_hash(pid, ms.idx)
                fill = score.fill_status(pid, ms.idx)
                entry["status"] = fill["status"]
                entry["expected"] = fill["expected"]
                entry["actual"] = fill["actual"]
                entry["content"] = score.cell_content(pid, ms.idx)

            cells["%s:%d" % (pid, ms.idx)] = entry

    return cells, stacks_json, system_bbox_cache


def build_manifest(book, mapping_result, sheet_numbers, omr_path, mxl_path,
                    system_bbox_cache, generated_at, out_dir):
    part_ids = mapping_result.part_ids

    sheets = []
    for n in sheet_numbers:
        w, h = book.picture_size(n)
        sheets.append({
            "sheet": n, "width": w, "height": h,
            "crops": {"ui": "crops/ui/page-%d.webp" % n},
        })

    by_idx = {}
    for ms in mapping_result.stacks:
        by_idx.setdefault((ms.sheet, ms.system), []).append(ms.idx)

    systems = []
    for (sheet_no, system_id), idx_list in sorted(by_idx.items()):
        x, y, w, h = system_bbox_cache[(sheet_no, system_id)]
        systems.append({
            "sheet": sheet_no, "system": system_id,
            "idxFrom": min(idx_list), "idxTo": max(idx_list),
            "bbox": _bbox_dict(x, y, w, h),
            "crops": {
                "ai": "crops/ai/system-%d-%d.png" % (sheet_no, system_id),
                "ui": "crops/ui/system-%d-%d.webp" % (sheet_no, system_id),
            },
        })
    systems.sort(key=lambda s: s["idxFrom"])

    return {
        "version": 1,
        "generatedAt": generated_at,
        "tool": {"name": "review_prepare.py", "version": TOOL_VERSION},
        # NOTE: source.omr / source.musicxml are bare path STRINGS relative to the run
        # directory (out_dir), not {path,sha256} objects -- review/apply.py's
        # resolve_manifest_path() reads them directly as paths, so this shape is
        # load-bearing. Older manifests hold repo-root-relative paths; the resolver tries
        # the run directory first and then falls back to the repo root / cwd, so both work.
        # The sha256es (for detecting that the underlying files changed) live under the
        # sibling *Sha256 keys instead.
        "source": {
            "omr": os.path.relpath(omr_path, out_dir).replace(os.sep, "/"),
            "musicxml": os.path.relpath(mxl_path, out_dir).replace(os.sep, "/"),
            "omrSha256": sha256_file(omr_path),
            "musicxmlSha256": sha256_file(mxl_path),
        },
        "sheets": sheets,
        "parts": [{"id": pid, "name": PART_NAMES.get(pid, pid)} for pid in part_ids],
        "systems": systems,
        "mappingWarnings": [w.to_dict() for w in mapping_result.warnings],
        "measureCounts": dict(mapping_result.measure_counts),
        "cellCount": mapping_result.cell_count,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--omr", required=True, help="path to the .omr project (zip)")
    ap.add_argument("--musicxml", required=True, help="path to the (uncompressed) .musicxml")
    ap.add_argument("--out", required=True, help="output run directory, e.g. runs/book/run")
    ap.add_argument("--sheets", default=None,
                     help="sheet range/list, e.g. '1-4' (default: every sheet in the .omr)")
    ap.add_argument("--force", action="store_true", help="regenerate crops that already exist")
    args = ap.parse_args(argv)

    omr_path = os.path.abspath(args.omr)
    mxl_path = os.path.abspath(args.musicxml)
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)

    sheets = parse_sheet_spec(args.sheets) if args.sheets else None
    print("loading .omr ...")
    book = OmrBook.load(omr_path, sheets)
    sheet_numbers = sheets if sheets is not None else book.sheet_numbers

    print("mapping .omr stacks <-> MusicXML idx (sheets %s) ..." % sheet_numbers)
    mapping_result = build_mapping(book, mxl_path, sheet_numbers)
    print("  %d idx x %d parts = %d cells, %d mapping warning(s)"
          % (len(mapping_result.stacks), len(mapping_result.part_ids),
             mapping_result.cell_count, len(mapping_result.warnings)))
    for w in mapping_result.warnings:
        print("  ! %s" % w.to_dict())

    print("generating crops (force=%s) ..." % args.force)
    crop_stats = crops.generate_crops(book, mapping_result, out_dir, force=args.force)
    print("  wrote %d, skipped %d (already existed), %d sheet(s), %.1fs"
          % (crop_stats["written"], crop_stats["skipped"], crop_stats["sheets"],
             crop_stats["seconds"]))

    score = None
    if Score is not None:
        try:
            score = Score.load(mxl_path)
            print("review.score.Score loaded OK -- enriching cells with content/hash/status")
        except Exception as e:  # noqa: BLE001 -- report and continue without content enrichment
            print("WARNING: review.score.Score.load() failed (%s) -- "
                  "cells.json will have content/hash/status = null" % e, file=sys.stderr)
            score = None
    else:
        print("WARNING: review.score could not be imported -- "
              "cells.json will have content/hash/status = null", file=sys.stderr)

    _, xml_layouts = read_musicxml_layout(mxl_path)

    print("building cells.json / manifest.json ...")
    cells, stacks_json, system_bbox_cache = build_cells_and_stacks(
        book, mapping_result, score, xml_layouts, out_dir)
    generated_at = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = build_manifest(book, mapping_result, sheet_numbers, omr_path, mxl_path,
                               system_bbox_cache, generated_at, out_dir)

    cells_doc = {"cells": cells, "stacks": stacks_json}
    if score is None:
        cells_doc["scoreUnavailable"] = True

    _write_json_atomic(os.path.join(out_dir, "manifest.json"), manifest)
    _write_json_atomic(os.path.join(out_dir, "cells.json"), cells_doc)
    print("  wrote manifest.json (%d systems, %d sheets) and cells.json (%d cells, %d stacks)"
          % (len(manifest["systems"]), len(manifest["sheets"]), len(cells), len(stacks_json)))

    phase1_dir = os.path.join(out_dir, "phase1")
    os.makedirs(phase1_dir, exist_ok=True)
    marks_path = os.path.join(phase1_dir, "marks.json")
    if score is not None and phase1_checks is not None:
        marks = phase1_checks(score, mapping_result)
        merged = write_rule_marks(marks_path, marks, "structure")
        by_cat = {}
        for m in marks:
            by_cat[m["category"]] = by_cat.get(m["category"], 0) + 1
        print("  phase1 rule checks: %d mark(s) (%s); phase1/marks.json now has %d total"
              % (len(marks), by_cat, len(merged)))
    else:
        print("  skipped phase1 rule checks (review.score / review.checks unavailable)")

    print("done: %s" % out_dir)


if __name__ == "__main__":
    main()
