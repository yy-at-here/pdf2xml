# pdf2xml

Scanned PDF scores → MusicXML, via [Audiveris](https://github.com/Audiveris/audiveris) OMR.

## Requirements

macOS (Apple Silicon or Intel). Nothing else — the Audiveris app bundle ships its
own JRE, so no system JDK is needed.

## Setup

```sh
bin/setup-audiveris.sh
```

This installs `Audiveris.app` into `~/Applications` from the official signed DMG
and drops the Tesseract English model into Audiveris' OCR folder. It is
idempotent, so re-running it is harmless.

Pin a different release with `AUDIVERIS_VERSION=5.10.2 bin/setup-audiveris.sh`,
or add OCR languages with `OCR_LANGS="eng deu ita" bin/setup-audiveris.sh`.

## Usage

```sh
bin/pdf2musicxml.sh scoredata/korngold_quartet.pdf          # → output/
bin/pdf2musicxml.sh scoredata/score.pdf build/              # custom output dir
SHEETS="1 4-5" bin/pdf2musicxml.sh scoredata/score.pdf      # selected pages only
```

Each run writes:

| File | What it is |
| --- | --- |
| `<name>.mxl` | Compressed MusicXML — open this in MuseScore, Finale, Sibelius, Dorico |
| `<name>.musicxml` | The same document, uncompressed, for diffing and scripting |
| `<name>.omr` | Audiveris project file — reopen it in the GUI to correct recognition errors |
| `<name>-<timestamp>.log` | Full transcription log |

Audiveris splits a book at movement boundaries, so a multi-movement work yields
one `.mxl`/`.musicxml` pair per movement — `<name>.mvt1.mxl`, `<name>.mvt2.mxl`,
and so on — rather than a single file. There is one `.omr` for the whole book.

## Final output

`output-final/` — all four movements, patched build at 600 DPI. Every movement
passes the positional check, so it loads correctly in OpenSheetMusicDisplay:

| movement | measures per part | notes | measures not filling their meter |
| --- | --- | --- | --- |
| mvt1 | 139 / 139 / 139 / 139 | 3,162 | 298 of 527 |
| mvt2 | 192 / 192 / 192 / 192 | 3,113 | 104 of 701 |
| mvt3 | 109 / 109 / 109 / 109 | 1,497 | 170 of 413 |
| mvt4 | 364 / 364 / 364 / 364 | 4,899 | 192 of 1,360 |

Zero holes and zero export failures across the book, against 33/2/16/10 holes in
the stock 300 DPI run under `output/`.

The rightmost column is the defect this does **not** fix: within a measure, notes
and rests are still missed or misread, so a bar often does not add up to its time
signature. That displaces notes inside the bar but no longer displaces the bars
themselves — which is the difference between a chord missing a note and a chord
built from the wrong bar.

## Results for `scoredata/korngold_quartet.pdf`

Korngold, String Quartet No. 2 in E♭ major, Op. 26 — 35 scanned pages (JBIG2
bitonal, no text layer). Transcribed in ~52 minutes on an M-series Mac into four
movements, all well-formed MusicXML 4.0.3 with 4 parts each:

| Movement | Title recognised | Measures/part | Notes |
| --- | --- | --- | --- |
| mvt1 | *(title page: "Streichquartett Nr. 2 / Es-Dur / Erich Wolfgang Korngold")* | 128–135 | 3,327 |
| mvt2 | Intermezzo | 193–194 | 3,522 |
| mvt3 | Larghetto | 104–106 | 1,599 |
| mvt4 | Waltz (Finale) | 359–364 | 5,617 |

The measure counts vary by a few bars *between parts of the same movement*, which
is the clearest signal of where the OMR needs review. The log attributes most of
it to 47 multi-measure rests whose bar count was not read (`Multirest with no
measure count, using default value 1`). A further 74 warnings are Audiveris
dropping hairpins it could not place in time (`Error visiting Measure`), so
expect missing crescendo/diminuendo wedges. Treat the output as a first draft to
correct in the GUI, not as a finished edition.

## Accuracy verification and experimental patches (movement 1, pages 1-4)

Pages 1-4 of movement 1 (66 measures, 264 measure/part cells) were checked
cell by cell against the score images for pitch, beat position and duration.
Only 101 of the 264 cells matched the print; the 271 discrepancies, the
structural errors that shift everything after them, and the per-measure
transcriptions are in:

- `docs/verification-mvt1-p1-4.md` — consolidated table (Japanese prose, English cells)
- `docs/verification/page-{1..4}.md` — per-page evidence
- `docs/rootcause/` — where in the Audiveris 5.11.0 source each error class
  comes from, what was tried, and what it measured (`README.md` is the index)
- `docs/audiveris-source-map.md` — map of the relevant Audiveris classes
- `patches/experimental/` — the resulting patches (see its `README.md`; these
  are measured on 4 pages of one score only and are not applied by
  `bin/build-patched-audiveris.sh`)
- `docs/verification-patched-p1-4.md` — before/after measurement of the patch
  set on the same 4 pages

Measured on those pages, the combined patch set (`all-A-C-D-E-FG.patch` with
`Template.maxDistanceLow` left at its stock 0.40) raises the share of cells
whose durations fill the bar from 37.5% to 58.5%, removes the phantom measure
and the duplicated measure numbers, and fixes 74 of the 271 discrepancies
while introducing 9 new ones.

## Fixing recognition errors

OMR output is a starting point, not a finished edition. To correct it, open the
`.omr` file in the Audiveris GUI, fix the symbols in place, and re-export:

```sh
open -a ~/Applications/Audiveris.app output/korngold_quartet.omr
```

Editing the `.omr` and re-exporting is preferable to hand-editing the MusicXML,
because the corrections survive the next re-export.

## The dropped-measure bug (and the patch for it)

Stock Audiveris 5.11 loses whole measures from the MusicXML. It is not an OMR
failure — the measures are present and consistent in the `.omr`; they are
discarded during export:

- `PartwiseBuilder.WedgeIterators` sorts a measure's hairpins by time offset.
- A measure whose rhythm could not be resolved leaves its chords with a **null**
  time offset, and the comparator dereferences it — `NullPointerException`.
- `processMeasure` catches every exception by **removing the measure** from the
  output, so one unplaceable hairpin costs every note in that bar.

The log names each casualty: `Error visiting Measure{#2P3} in {Page#1.1}`. Those
lines correspond exactly to the holes reported by `bin/check_alignment.py`.

`patches/0001-wedge-null-timeoffset.patch` skips the unplaceable hairpin instead
of the measure. Build and install it alongside the stock app with:

```sh
bin/build-patched-audiveris.sh                       # → ~/Applications/Audiveris-patched.app
APP=~/Applications/Audiveris-patched.app DPI=600 \
  bin/pdf2musicxml.sh scoredata/korngold_quartet.pdf output/
```

Measured on movement 1 (8 pages):

| build | export failures | measures per part | holes |
| --- | --- | --- | --- |
| 300 DPI stock | 25 | 135 / 131 / 130 / 128 | 33 (6.1%) |
| 450 DPI stock | 25 | 137 / 134 / 138 / 134 | 24 (4.3%) |
| 600 DPI stock | 17 | 135 / 138 / 135 / 131 | 15 (2.8%) |
| **600 DPI patched** | **0** | **139 / 139 / 139 / 139** | **0** |

Resolution helps here only indirectly: better recognition resolves more rhythms,
so fewer hairpins end up unplaceable and fewer measures trip the bug. The patch
removes the failure mode outright.

## Checking the output

OMR output looks plausible even where it is wrong, so check it mechanically
before trusting it:

```sh
python3 bin/check_alignment.py 'output/*.musicxml'          # do the parts line up?
python3 bin/find_barline_errors.py output/korngold.musicxml # where exactly do they not?
```

`check_alignment.py` answers the question that matters when the parts get stacked
into chords: do all parts agree on how many measures there are, and from which
measure do they stop agreeing? If they disagree, measure N is different music in
different parts, and any harmonic analysis of that range is wrong in a way that
still looks well-formed.

**How much a hole costs depends entirely on the reader**, so the tool reports both:

- **By measure number** (music21 and anything that looks up `measure(n)`): a hole
  is just one voice missing from that bar. The parts stay in step.
- **By position** (OpenSheetMusicDisplay, and therefore the `tonaly` app): OSMD's
  `InstrumentReader` walks each part's measure list by index and never reads the
  `number` attribute, and `MusicSheetReader` stops the whole read as soon as any
  one part runs out. So a single hole puts that part **permanently one bar out of
  step**, and the score is **truncated to the shortest part**. Stock 600 DPI output
  of movement 1 (135/138/135/131 measures) diverges at index 7 and loses the last
  8 bars entirely.

This is why the export patch matters more than any recognition tuning: it is what
makes the measure sequences identical, which is the condition OSMD needs.

Four more stdlib-only scripts support cell-level verification against the
score images (they were used for `docs/verification-*.md`):

```sh
python3 bin/dump_mxl.py out.musicxml dump/          # per page/system/measure/part event dump with OK/UNDERFULL/OVERFULL
python3 bin/compare_mxl.py ref.musicxml test.musicxml --measures 66   # which (part, measure) cells differ
python3 bin/detect_systems.py render/page-1.png     # system y-ranges of a 300 dpi page render
python3 bin/crop_systems.py render/ crops/ 1:3 2:4  # crop each system (and L/R halves) for reading
```

`find_barline_errors.py` localises the cause. Every part of a system shares the
same barlines, so the parts' measure-width sequences should match; where one part
is short an entry, Audiveris merged two measures by missing a barline. It reports
each such spot as page / system / measure / part, which is a checklist to work
through in the GUI rather than an open-ended proofread.

Measured on movement 1 at 450 DPI: 21 missing barlines across 7 pages, leaving the
four parts at 137/134/138/134 measures. Fixing those in the GUI is what makes the
export usable for analysis; re-running the OMR with different settings does not.

## Notes

- **The OCR model must be the legacy-capable one.** Audiveris drives Tesseract in
  legacy engine mode, so `eng.traineddata` has to come from `tesseract-ocr/tessdata`
  (~22 MB). The LSTM-only `tessdata_fast` / `tessdata_best` builds are smaller but
  fail with `Could not initialize TessBaseAPI languages: eng in legacy mode`, and
  the symptom is silent: transcription still succeeds, it just yields no text at
  all — no title, no tempo marks, no dynamics wording.
- **Do not pass `-force` without `-step`.** In Audiveris 5.11 that combination
  throws `NullPointerException` in `SheetStub.reachStep` and aborts the book. To
  redo a book, delete its `.omr` file instead.
- **`-swap` matters for long books.** It releases each sheet after processing;
  without it a 35-page score can exhaust the bundle's 8 GB heap.
- Audiveris names parts `Voice` when a system has no printed instrument names to
  OCR. Rename them in your notation editor, or in the `.omr` via the GUI.
- **Resolution is not the main lever.** Going from 300 to 450 DPI on movement 1 cut
  malformed measures from 60.5% to 55.4% and part misalignment from 7 measures to
  4, but the parts still diverge at the same bar. The residual damage is missed
  barlines, which is a recognition failure the GUI fixes and a re-run does not.
- Movement/page map for `korngold_quartet.pdf`, for use with `SHEETS`:
  mvt1 = `1-8`, mvt2 = `9-17`, mvt3 = `18-22`, mvt4 = `23-35`.
- `scoredata/` is gitignored — source PDFs stay out of the repository.

## License

The code in this repository is released under the [MIT License](LICENSE).

The score itself (the source PDF, page images, OMR output, review runs and any
transcribed measures) is not part of this repository and is excluded via
`.gitignore`. Audiveris is a separate AGPL-3.0 project and is not bundled here;
`bin/setup-audiveris.sh` / `bin/build-patched-audiveris.sh` fetch and build it.
