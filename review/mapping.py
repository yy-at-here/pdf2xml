#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/mapping.py -- match .omr stacks (sheet -> system -> stack) to MusicXML idx.

Python 3.8 / stdlib only. Does **not** import review/score.py: the only things needed here
(measure count per part, <print new-system/new-page>, <measure width>) are read straight off
the MusicXML with xml.etree.ElementTree, the same way tools/dump_mxl.py does it -- so this
module builds and is testable even before review/score.py exists.

The core idea: an OMR "stack" (``review.omr.Stack``) already *is* the spec's "スタック"
(review-tool.md §2: "ある idx の全パート") -- Audiveris draws one stack per measure column,
shared by every part in the system. So mapping is "list the real stacks of every requested
sheet, in document order (sheet asc, system asc, left-to-right within a system), and zip that
list against idx 0..N-1 of the MusicXML's own document order (derived from the reference
part's <print new-system/new-page> breaks)". Three checks catch a mismatch without needing to
know *where* it is caused by a phantom/missing measure (review-tool.md §10):

    (a) per (sheet, system): count(real OMR stacks) == count(XML idx in that system)
    (b) per (sheet, system): the stacks' left-right widths and the XML measures' <width>
        attribute have (roughly) the same ratios to each other
    (c) every part has the same total measure count

Any check that fails does not stop the run -- it is recorded in ``MappingResult.warnings``
(-> manifest.json's ``mappingWarnings``) and mapping continues on a best-effort basis
(shorter of the two counts, by position) so the rest of the book can still be inspected.
"""

import os
import xml.etree.ElementTree as ET

REF_PART_INDEX = 0  # use the first part (document order) as the layout reference, like
                     # dump_mxl.py does; all 4 parts are cross-checked against it (check c).

WIDTH_RATIO_WARN = 0.06  # abs(omr_ratio - xml_ratio) beyond this -> mapping warning


class XmlPartLayout(object):
    """Cheap ElementTree-only view of one MusicXML <part>: idx, width, new-system/new-page."""

    __slots__ = ("part_id", "measures")  # measures: list of dict(idx, number, implicit, width,
                                          #                        new_system, new_page)

    def __init__(self, part_id, measures):
        self.part_id = part_id
        self.measures = measures


def read_musicxml_layout(musicxml_path):
    """Return (part_ids, {part_id: XmlPartLayout}) in document order."""
    tree = ET.parse(musicxml_path)
    root = tree.getroot()
    part_ids = []
    layouts = {}
    for part_el in root.findall("part"):
        pid = part_el.get("id")
        part_ids.append(pid)
        measures = []
        for idx, m in enumerate(part_el.findall("measure")):
            pr = m.find("print")
            width = m.get("width")
            try:
                width = float(width) if width is not None else None
            except ValueError:
                width = None
            measures.append({
                "idx": idx,
                "number": m.get("number"),
                "implicit": m.get("implicit") == "yes",
                "width": width,
                "new_system": pr is not None and pr.get("new-system") == "yes",
                "new_page": pr is not None and pr.get("new-page") == "yes",
            })
        layouts[pid] = XmlPartLayout(pid, measures)
    return part_ids, layouts


def derive_xml_pages(measures):
    """Group a part's measures (as from XmlPartLayout.measures) into pages -> systems -> idxs.

    Returns a list of pages; each page is a list of systems; each system is a list of idx
    (ints), in document order. Mirrors tools/dump_mxl.py's derive_page_system: idx 0 always
    starts page 1 / system 1, a ``new-page`` measure starts a new page (and resets system to
    1), a ``new-system`` measure starts a new system within the current page.
    """
    pages = []
    cur_page = None
    cur_system = None
    for m in measures:
        idx = m["idx"]
        if idx == 0:
            cur_page = []
            pages.append(cur_page)
            cur_system = [idx]
            cur_page.append(cur_system)
        elif m["new_page"]:
            cur_page = []
            pages.append(cur_page)
            cur_system = [idx]
            cur_page.append(cur_system)
        elif m["new_system"]:
            cur_system = [idx]
            cur_page.append(cur_system)
        else:
            cur_system.append(idx)
    return pages


class MappingWarning(object):
    __slots__ = ("kind", "sheet", "system", "detail", "omr_count", "xml_count")

    def __init__(self, kind, sheet, system, detail, omr_count=None, xml_count=None):
        self.kind = kind          # "count-mismatch" | "width-ratio" | "part-disagreement" |
                                   # "measure-count-mismatch" | "sheet-page-count-mismatch"
        self.sheet = sheet
        self.system = system
        self.detail = detail
        # only set for kind == "count-mismatch" at (sheet, system) granularity; lets
        # review/checks.py's r4 pick measure-split vs measure-merge without re-parsing detail.
        self.omr_count = omr_count
        self.xml_count = xml_count

    def to_dict(self):
        return {"kind": self.kind, "sheet": self.sheet, "system": self.system,
                "detail": self.detail}


class MappedStack(object):
    """One idx's worth of mapping result: the OMR stack it was matched to."""

    __slots__ = ("idx", "sheet", "system", "stack_id", "left", "right", "special",
                 "expected", "duration", "excess", "abnormal_parts")

    def __init__(self, idx, sheet, system, stack, abnormal_parts):
        self.idx = idx
        self.sheet = sheet
        self.system = system
        self.stack_id = stack.id
        self.left = stack.left
        self.right = stack.right
        self.special = stack.special
        self.expected = stack.expected
        self.duration = stack.duration
        self.excess = stack.excess
        self.abnormal_parts = abnormal_parts  # list of part_id, doc order

    def to_dict(self):
        return {
            "idx": self.idx, "sheet": self.sheet, "system": self.system,
            "stackId": self.stack_id, "left": self.left, "right": self.right,
            "special": self.special, "omrExpected": self.expected,
            "omrDuration": self.duration, "omrExcess": self.excess,
            "abnormalParts": list(self.abnormal_parts),
        }


class MappingResult(object):
    __slots__ = ("stacks", "warnings", "part_ids", "measure_counts")

    def __init__(self, stacks, warnings, part_ids, measure_counts):
        self.stacks = stacks                  # list of MappedStack, idx order (0..N-1)
        self.warnings = warnings              # list of MappingWarning
        self.part_ids = part_ids              # doc-order list, e.g. ['P1','P2','P3','P4']
        self.measure_counts = measure_counts  # {part_id: int}

    @property
    def cell_count(self):
        return len(self.stacks) * len(self.part_ids)


def _width_ratio_check(sheet, system_no, omr_stacks, xml_widths, warnings):
    """Check (b): within one system, do stack-width ratios match XML <width> ratios?"""
    if not xml_widths or any(w is None for w in xml_widths):
        return
    omr_widths = [s.right - s.left for s in omr_stacks]
    omr_total = float(sum(omr_widths))
    xml_total = float(sum(xml_widths))
    if omr_total <= 0 or xml_total <= 0:
        return
    for i, (ow, xw) in enumerate(zip(omr_widths, xml_widths)):
        or_ratio = ow / omr_total
        xr_ratio = xw / xml_total
        if abs(or_ratio - xr_ratio) > WIDTH_RATIO_WARN:
            warnings.append(MappingWarning(
                "width-ratio", sheet, system_no,
                "stack #%d (omr id=%s, left=%d right=%d, ratio=%.3f) vs xml width=%s "
                "(ratio=%.3f): diff %.3f exceeds %.3f"
                % (i, omr_stacks[i].id, omr_stacks[i].left, omr_stacks[i].right, or_ratio,
                   xml_widths[i], xr_ratio, abs(or_ratio - xr_ratio), WIDTH_RATIO_WARN)))


def build_mapping(omr_book, musicxml_path, sheet_numbers):
    """Match every real OMR stack in ``sheet_numbers`` (ascending) to a MusicXML idx.

    ``sheet_numbers`` must be given in the order the pages appear in the MusicXML (normally
    just ``[1, 2, 3, ...]``, i.e. sheet N == MusicXML page N for a run that starts at the
    beginning of a movement). Returns a MappingResult.
    """
    part_ids, layouts = read_musicxml_layout(musicxml_path)
    measure_counts = {pid: len(layouts[pid].measures) for pid in part_ids}

    warnings = []
    # check (c): every part has the same measure count
    counts = set(measure_counts.values())
    if len(counts) > 1:
        warnings.append(MappingWarning(
            "measure-count-mismatch", None, None,
            "parts disagree on total measure count: %s"
            % {pid: measure_counts[pid] for pid in part_ids}))

    ref_pid = part_ids[REF_PART_INDEX]
    ref_measures = layouts[ref_pid].measures
    xml_pages = derive_xml_pages(ref_measures)  # list[page] of list[system] of list[idx]

    # cross-check: do the other parts agree with the reference part on where the breaks are?
    ref_breaks = [(m["idx"], m["new_system"], m["new_page"]) for m in ref_measures]
    for pid in part_ids:
        if pid == ref_pid:
            continue
        other = layouts[pid].measures
        other_breaks = [(m["idx"], m["new_system"], m["new_page"]) for m in other]
        if other_breaks != ref_breaks:
            warnings.append(MappingWarning(
                "part-disagreement", None, None,
                "part %s's <print new-system/new-page> breaks differ from reference part %s"
                % (pid, ref_pid)))

    if len(xml_pages) != len(sheet_numbers):
        warnings.append(MappingWarning(
            "sheet-page-count-mismatch", None, None,
            "MusicXML has %d page(s) of breaks but %d sheet(s) were requested (%s)"
            % (len(xml_pages), len(sheet_numbers), sheet_numbers)))

    mapped = []
    n_pages = min(len(xml_pages), len(sheet_numbers))
    for page_i in range(n_pages):
        sheet_no = sheet_numbers[page_i]
        xml_systems = xml_pages[page_i]  # list of list[idx]
        omr_systems = omr_book.systems(sheet_no)  # list of System, doc order

        n_sys = min(len(xml_systems), len(omr_systems))
        if len(xml_systems) != len(omr_systems):
            warnings.append(MappingWarning(
                "count-mismatch", sheet_no, None,
                "sheet %d: %d OMR system(s) vs %d XML system(s) of breaks"
                % (sheet_no, len(omr_systems), len(xml_systems))))

        for sys_i in range(n_sys):
            xml_idxs = xml_systems[sys_i]
            omr_system = omr_systems[sys_i]
            real_stacks = omr_system.real_stacks()

            if len(xml_idxs) != len(real_stacks):
                warnings.append(MappingWarning(
                    "count-mismatch", sheet_no, omr_system.id,
                    "%d real OMR stack(s) (ids=%s) vs %d XML measure(s) (idx=%s..%s)"
                    % (len(real_stacks), [s.id for s in real_stacks],
                       len(xml_idxs), xml_idxs[0] if xml_idxs else None,
                       xml_idxs[-1] if xml_idxs else None),
                    omr_count=len(real_stacks), xml_count=len(xml_idxs)))

            n_pair = min(len(xml_idxs), len(real_stacks))
            paired_idxs = xml_idxs[:n_pair]
            paired_stacks = real_stacks[:n_pair]

            xml_widths = [next((m["width"] for m in ref_measures if m["idx"] == idx), None)
                          for idx in paired_idxs]
            _width_ratio_check(sheet_no, omr_system.id, paired_stacks, xml_widths, warnings)

            for idx, stack in zip(paired_idxs, paired_stacks):
                abnormal_parts = []
                for pid in omr_system.part_order:
                    staff = omr_system.parts[pid]
                    if stack.id in staff.abnormal_ids:
                        abnormal_parts.append(pid)
                mapped.append(MappedStack(idx, sheet_no, omr_system.id, stack, abnormal_parts))

    mapped.sort(key=lambda ms: ms.idx)
    return MappingResult(mapped, warnings, part_ids, measure_counts)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from review.omr import OmrBook, parse_sheet_spec  # noqa: E402

    if len(sys.argv) < 3:
        print("usage: python3 mapping.py <path.omr> <path.musicxml> [sheets, e.g. 1-4]",
              file=sys.stderr)
        sys.exit(2)
    sheets = parse_sheet_spec(sys.argv[3]) if len(sys.argv) > 3 else None
    book = OmrBook.load(sys.argv[1], sheets)
    sheet_numbers = sheets if sheets is not None else book.sheet_numbers
    result = build_mapping(book, sys.argv[2], sheet_numbers)
    print("mapped %d idx x %d parts = %d cells"
          % (len(result.stacks), len(result.part_ids), result.cell_count))
    print("warnings: %d" % len(result.warnings))
    for w in result.warnings:
        print(" ", w.to_dict())
