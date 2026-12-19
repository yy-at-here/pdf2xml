#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review/omr.py -- read an Audiveris .omr project file (a zip) for the AI review tool.

Python 3.8 / stdlib only. Exposes the sheet -> system -> stack / staff coordinates that
``review/mapping.py`` and ``review/crops.py`` build on:

- ``book.xml``        lists every sheet in the book (only sheets 1..4 have been processed
                       for this run; later sheets have empty ``<steps/>``).
- ``sheet#N/sheet#N.xml``  per-sheet geometry: ``<picture>`` (page image size in px),
                       ``<page><system>`` containing ``<stack>`` (one per measure column,
                       shared by all parts) and ``<part>`` (one per instrument, with a
                       ``<staff>`` giving the 5 staff-line polylines and a flat list of
                       ``<measure>`` elements -- one per stack id, carrying
                       ``abnormal="true"`` when Audiveris flagged that part/measure).
- ``sheet#N/BINARY.png``  the 600dpi bitonal page render the stacks/staves are measured on.

A ``<stack special="CAUTIONARY">`` is the courtesy-symbols column printed at the end of a
system (clef/key/time reminders before the line break); it is not a measure and callers that
want real measures should filter it out (``System.real_stacks()``).

Usage (library only -- no CLI)::

    from review.omr import OmrBook
    book = OmrBook.load("output-run3-p1-4/korngold_quartet.omr", sheets=[1, 2, 3, 4])
    book.picture_size(1)        # (5063, 7136)
    book.systems(1)             # [System(sheet=1, id=1, stacks=[...], ...), ...]
    book.binary_png_bytes(1)    # bytes of sheet#1/BINARY.png

Verified reference values (sheet 1, confirmed by hand against the page image, see
``docs/specs/review-tool.md``):

- system 1 (id=1): stack 0 left=849 right=1622 special=PICKUP ... stack 4 left=3870 right=4714
- system 2 (id=2): stack 5 left=315 right=1532, stack 6 1525-2532, stack 7 2531-3526,
  stack 8 3523-4713 (+ CAUTIONARY 4709-4812)
- system 3 (id=3): stack 9 left=314 right=1522 ... stack 12 3688-4710
- system 2 staff y (round(min(topline.y)) .. round(max(bottomline.y))):
  P1 2994-3147, P2 3389-3536, P3 3762-3910, P4 4141-4285
"""

import re
import xml.etree.ElementTree as ET
import zipfile

SHEET_XML_RE = re.compile(r"^sheet#(\d+)/sheet#\1\.xml$")


def parse_sheet_spec(spec):
    """``"1-4"`` / ``"1,3,4"`` / ``"2"`` -> sorted list of unique ints.

    Accepts a comma-separated list of single numbers or ``a-b`` ranges (both ends
    inclusive). Whitespace around commas/dashes is tolerated.
    """
    out = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a.strip()), int(b.strip())
            if a > b:
                a, b = b, a
            out.update(range(a, b + 1))
        else:
            out.add(int(part))
    return sorted(out)


def _interp_y(points, x):
    """Piecewise-linear interpolation of a polyline's y at a given x.

    ``points`` is a list of ``(x, y)`` tuples (not required to be pre-sorted).
    Extrapolates linearly from the nearest end segment when ``x`` is outside the
    polyline's own x range (the 5 staff-line polylines only span the staff itself,
    but a cell/stack/system crop can reach slightly beyond it via the interline margin).
    """
    pts = sorted(points, key=lambda p: p[0])
    if len(pts) == 1:
        return pts[0][1]
    if x <= pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
    elif x >= pts[-1][0]:
        (x0, y0), (x1, y1) = pts[-2], pts[-1]
    else:
        x0 = y0 = x1 = y1 = None
        for i in range(len(pts) - 1):
            if pts[i][0] <= x <= pts[i + 1][0]:
                (x0, y0), (x1, y1) = pts[i], pts[i + 1]
                break
    if x1 == x0:
        return y0
    t = (x - x0) / (x1 - x0)
    return y0 + t * (y1 - y0)


class Stack(object):
    """One measure column of a system (``<stack>``), shared by every part.

    ``id`` is the raw OMR id string (e.g. ``"8"``); real and CAUTIONARY stacks in the
    same system can share an id (Audiveris appends the courtesy column right after the
    real measure it previews), so ``id`` alone does not uniquely identify a stack --
    use document order instead.
    """

    __slots__ = ("id", "left", "right", "special", "expected", "duration", "excess")

    def __init__(self, id, left, right, special, expected, duration, excess):
        self.id = id
        self.left = left
        self.right = right
        self.special = special
        self.expected = expected
        self.duration = duration
        self.excess = excess

    def is_real(self):
        return self.special != "CAUTIONARY"

    def __repr__(self):
        return "Stack(id=%r, left=%r, right=%r, special=%r)" % (
            self.id, self.left, self.right, self.special)


class PartStaff(object):
    """One part's staff within a system: 5 staff-line polylines + per-measure ``abnormal``.

    ``lines`` is a list of 5 polylines (top to bottom), each a list of ``(x, y)`` floats,
    in the coordinates of the sheet's ``BINARY.png``. ``abnormal_ids`` is the set of stack
    ids (matching ``Stack.id``, including the ``"...C"`` suffix used for the measure
    element paired with a CAUTIONARY stack) for which this part's own ``<measure>`` had
    ``abnormal="true"``.
    """

    __slots__ = ("part_id", "omr_part_id", "left", "right", "lines", "abnormal_ids",
                 "measure_ids")

    def __init__(self, part_id, omr_part_id, left, right, lines, abnormal_ids, measure_ids):
        self.part_id = part_id
        self.omr_part_id = omr_part_id
        self.left = left
        self.right = right
        self.lines = lines
        self.abnormal_ids = abnormal_ids
        self.measure_ids = measure_ids

    @property
    def y_top(self):
        """Topmost y (smallest) of the top staff line, across all its points."""
        return min(p[1] for p in self.lines[0])

    @property
    def y_bottom(self):
        """Bottommost y (largest) of the bottom staff line, across all its points."""
        return max(p[1] for p in self.lines[-1])

    @property
    def interline(self):
        """(y_bottom - y_top) / 4 -- the average spacing between the 5 staff lines."""
        return (self.y_bottom - self.y_top) / 4.0

    def line_y_at(self, line_index, x):
        """Interpolated y of staff line ``line_index`` (0=top .. 4=bottom) at ``x``."""
        return _interp_y(self.lines[line_index], x)

    def staff_lines_range(self, x0, x1):
        """[(yLeft, yRight), ...] for all 5 lines (top to bottom), interpolated at x0/x1.

        Used to build cells.json's per-cell ``staffLines`` (so the UI can draw a pitch
        ruler across a cell even though the lines have a slight slope/skew).
        """
        return [(self.line_y_at(i, x0), self.line_y_at(i, x1))
                for i in range(len(self.lines))]


class System(object):
    """One system (``<system>``) within a sheet's single page: its stacks and parts."""

    __slots__ = ("sheet", "id", "stacks", "parts", "part_order")

    def __init__(self, sheet, id, stacks, parts, part_order):
        self.sheet = sheet
        self.id = id
        self.stacks = stacks
        self.parts = parts
        self.part_order = part_order

    def real_stacks(self):
        """Stacks in document (left-to-right) order, CAUTIONARY ones excluded."""
        return [s for s in self.stacks if s.is_real()]

    def content_bbox(self):
        """(left, top, right, bottom) union of every part's staff extent in this system."""
        lefts = [p.left for p in self.parts.values()]
        rights = [p.right for p in self.parts.values()]
        tops = [p.y_top for p in self.parts.values()]
        bottoms = [p.y_bottom for p in self.parts.values()]
        return min(lefts), min(tops), max(rights), max(bottoms)

    def avg_interline(self):
        vals = [p.interline for p in self.parts.values()]
        return sum(vals) / len(vals)


class Sheet(object):
    """One processed sheet (page image) of the book."""

    __slots__ = ("number", "picture_width", "picture_height", "systems")

    def __init__(self, number, picture_width, picture_height, systems):
        self.number = number
        self.picture_width = picture_width
        self.picture_height = picture_height
        self.systems = systems


def _part_id_of(omr_part_id):
    """OMR's ``<part id="1">`` (1-based, top-to-bottom document order) -> MusicXML ``"P1"``."""
    if omr_part_id and omr_part_id.isdigit():
        return "P" + omr_part_id
    return omr_part_id


def _parse_sheet_xml(sheet_number, data):
    root = ET.fromstring(data)
    picture = root.find("picture")
    pw, ph = int(picture.get("width")), int(picture.get("height"))

    pages = root.findall("page")
    if len(pages) != 1:
        raise ValueError("sheet#%d: expected exactly 1 <page>, found %d"
                          % (sheet_number, len(pages)))
    page = pages[0]

    systems = []
    for system_el in page.findall("system"):
        stacks = []
        for stack_el in system_el.findall("stack"):
            stacks.append(Stack(
                id=stack_el.get("id"),
                left=int(stack_el.get("left")),
                right=int(stack_el.get("right")),
                special=stack_el.get("special"),
                expected=stack_el.get("expected"),
                duration=stack_el.get("duration"),
                excess=stack_el.get("excess"),
            ))

        parts = {}
        part_order = []
        for part_el in system_el.findall("part"):
            omr_pid = part_el.get("id")
            pid = _part_id_of(omr_pid)
            staff_el = part_el.find("staff")
            lines = []
            for line_el in staff_el.find("lines").findall("line"):
                pts = [(float(pt.get("x")), float(pt.get("y")))
                       for pt in line_el.findall("point")]
                lines.append(pts)
            abnormal_ids = set()
            measure_ids = []
            for m_el in part_el.findall("measure"):
                mid = m_el.get("id")
                measure_ids.append(mid)
                if m_el.get("abnormal") == "true":
                    abnormal_ids.add(mid)
            parts[pid] = PartStaff(
                part_id=pid, omr_part_id=omr_pid,
                left=int(staff_el.get("left")), right=int(staff_el.get("right")),
                lines=lines, abnormal_ids=abnormal_ids, measure_ids=measure_ids,
            )
            part_order.append(pid)

        systems.append(System(
            sheet=sheet_number, id=int(system_el.get("id")),
            stacks=stacks, parts=parts, part_order=part_order,
        ))

    return Sheet(number=sheet_number, picture_width=pw, picture_height=ph, systems=systems)


class OmrBook(object):
    """Parsed view of the requested sheets of an ``.omr`` zip.

    Keeps the zip path around (not an open handle) so ``binary_png_bytes`` can be called
    lazily/repeatedly without holding the (potentially large) sheet XML for every sheet in
    memory at once beyond what ``load`` already parsed.
    """

    def __init__(self, omr_path, sheets):
        self.omr_path = omr_path
        self.sheets = sheets  # dict: sheet_number(int) -> Sheet

    @property
    def sheet_numbers(self):
        return sorted(self.sheets)

    def picture_size(self, sheet_number):
        s = self.sheets[sheet_number]
        return s.picture_width, s.picture_height

    def systems(self, sheet_number):
        return self.sheets[sheet_number].systems

    def binary_png_bytes(self, sheet_number):
        with zipfile.ZipFile(self.omr_path) as z:
            return z.read("sheet#%d/BINARY.png" % sheet_number)

    @classmethod
    def available_sheet_numbers(cls, omr_path):
        """Sheet numbers that actually have a ``sheet#N/sheet#N.xml`` entry in the zip."""
        with zipfile.ZipFile(omr_path) as z:
            nums = []
            for name in z.namelist():
                m = SHEET_XML_RE.match(name)
                if m:
                    nums.append(int(m.group(1)))
        return sorted(nums)

    @classmethod
    def load(cls, omr_path, sheets=None):
        """Parse the given sheets (default: every sheet with a ``sheet#N.xml`` in the zip).

        ``sheets`` is an iterable of 1-based sheet numbers (e.g. from ``parse_sheet_spec``).
        """
        with zipfile.ZipFile(omr_path) as z:
            available = cls.available_sheet_numbers(omr_path)
            if sheets is None:
                wanted = available
            else:
                wanted = sorted(set(sheets))
                missing = [n for n in wanted if n not in available]
                if missing:
                    raise ValueError(
                        "sheet(s) not present in %s: %s (available: %s)"
                        % (omr_path, missing, available))
            parsed = {}
            for n in wanted:
                data = z.read("sheet#%d/sheet#%d.xml" % (n, n))
                parsed[n] = _parse_sheet_xml(n, data)
        return cls(omr_path, parsed)


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python3 omr.py <path.omr> [sheets, e.g. 1-4]", file=sys.stderr)
        sys.exit(2)
    sheets = parse_sheet_spec(sys.argv[2]) if len(sys.argv) > 2 else None
    book = OmrBook.load(sys.argv[1], sheets)
    for n in book.sheet_numbers:
        w, h = book.picture_size(n)
        print("sheet %d: picture=%dx%d systems=%d"
              % (n, w, h, len(book.systems(n))))
        for system in book.systems(n):
            real = system.real_stacks()
            print("  system %d: %d real stacks (idx range n/a here), parts=%s"
                  % (system.id, len(real), system.part_order))
