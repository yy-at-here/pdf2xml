# pdf2xml

A pipeline for turning a scanned PDF score into a MusicXML you can trust:

```
PDF score ──► Audiveris OMR ──► AI proofreading review ──► MuseScore
             (omr/)             (review/, bin/, reviewer/)   (final hand fixes)
```

1. **OMR** — [Audiveris](https://github.com/Audiveris/audiveris) transcribes the PDF
   into MusicXML (`omr/`).
2. **AI review** — Claude compares every measure of that MusicXML against crops of
   the original page and leaves *marks* (suspected errors) with *proposals*
   (replacement measures). Structure (time signatures, key signatures, clefs,
   measure counts) is reviewed first, then the notes.
3. **Human approval** — a browser UI shows each mark next to the original crop;
   you approve, reject, or ask for a new proposal with a hint. Approved proposals
   are applied to `corrected.musicxml`; the input MusicXML is never modified.
4. **MuseScore** — whatever was marked "needs manual fix" is exported as a
   checklist (`manual-todo.md`) to finish by hand.

> **Validated scope.** The AI review has only been exercised on one score:
> Korngold, String Quartet No. 2, movement 1, pages 1-4. The prompts mention the
> clefs of a string quartet. Expect to adjust prompts and part names for other
> scores. No score data is included in this repository (see [License](#license)).

## Layout

| Path | What it is |
| --- | --- |
| `omr/` | Audiveris setup and batch transcription scripts (`setup-audiveris.sh`, `pdf2musicxml.sh`, `build-patched-audiveris.sh`) |
| `review/` | The review tool's Python package: score model, .omr reader, crops, rule checks, AI harness, apply engine, prompts |
| `bin/` | Command-line entry points of the review tool (`review_*.py`) |
| `reviewer/` | Review UI (Vite + React + OpenSheetMusicDisplay; a thin Node server calls the Python CLIs) |
| `tests/review/` | Python unit tests (`python3 -m unittest discover -s tests/review -p "test_*.py"`) |
| `tools/` | One-off OMR verification scripts (alignment, barline, measure dumps, page cropping) |
| `docs/specs/` | Specifications of the review tool and its data files (Japanese) |
| `runs/` | Review run directories `runs/<book>/<run>/` — **gitignored**, created by you |

Score material (`scoredata/`, `output*/`, `runs/`, test fixtures) is gitignored.
Tests that need it skip themselves when it is absent.

## Requirements

- macOS (Apple Silicon or Intel). Audiveris is installed by `omr/setup-audiveris.sh`;
  the app bundle ships its own JRE.
- Python 3.8+ (standard library only).
- [ImageMagick 7](https://imagemagick.org/) (`magick` on `PATH`, or set `REVIEW_MAGICK_BIN`).
- Node.js (for the review UI).
- [Claude Code](https://code.claude.com/docs) CLI. The AI review calls
  `claude -p`, so it consumes **your own Claude plan / usage**. Measured with Sonnet:
  about 3–3.5 minutes and about $0.20–0.22 at list price per measure stack
  (one measure × all parts) for the note review, and about 35–40 s / ~$0.10 per
  system for the structure review. Use `--dry-run` and `--limit-calls` to stay in
  control. Override the executable with `REVIEW_CLAUDE_BIN`.

## Quick start

### 1. OMR: PDF → MusicXML

```sh
omr/setup-audiveris.sh                                   # installs ~/Applications/Audiveris.app
omr/pdf2musicxml.sh scoredata/score.pdf output/          # → output/score.{mxl,musicxml,omr}
SHEETS="1-4" DPI=600 omr/pdf2musicxml.sh scoredata/score.pdf output/
```

`setup-audiveris.sh` installs Audiveris from the official signed DMG and drops the
Tesseract English model into Audiveris' OCR folder. It is idempotent. Pin a
release with `AUDIVERIS_VERSION=5.10.2`, or add OCR languages with
`OCR_LANGS="eng deu ita"`.

Each run writes:

| File | What it is |
| --- | --- |
| `<name>.mxl` | Compressed MusicXML — open this in MuseScore, Finale, Sibelius, Dorico |
| `<name>.musicxml` | The same document, uncompressed — input to the review tool |
| `<name>.omr` | Audiveris project file — the review tool reads its symbol coordinates |
| `<name>-<timestamp>.log` | Full transcription log |

Audiveris splits a book at movement boundaries, so a multi-movement work yields
one `.mxl`/`.musicxml` pair per movement (`<name>.mvt1.mxl`, …) and one `.omr`
for the whole book. Stock Audiveris 5.11 drops whole measures on export; see
[The dropped-measure bug](#the-dropped-measure-bug-and-the-patch-for-it) for the
patched build.

### 2. Prepare a review run

```sh
python3 bin/review_prepare.py \
    --omr output/score.omr --musicxml output/score.musicxml \
    --out runs/score/p1-4 --sheets 1-4
```

This maps every `.omr` measure stack to its MusicXML measure, crops cell / stack /
system / page images from the page renders, runs the rule checks, and writes
`manifest.json`, `cells.json`, `crops/` and `phase1/marks.json` into the run
directory. Source paths in `manifest.json` are stored relative to the run
directory. `python3 bin/review_check.py --run runs/score/p1-4 --phase 1` re-runs
the rule checks.

### 3. Phase 1 — structure (AI, then UI)

```sh
python3 bin/review_ai.py run --run runs/score/p1-4 --phase 1 --tag s1 --dry-run   # inspect the prompts first
python3 bin/review_ai.py run --run runs/score/p1-4 --phase 1 --tag s1             # one claude -p call per system
python3 bin/review_ai.py promote --run runs/score/p1-4 --phase 1 --tag s1         # → phase1/marks.json
```

Then review the marks in the UI:

```sh
cd reviewer && npm install && npm run dev       # http://127.0.0.1:5180/
```

The UI lists every `runs/<book>/<run>/` (override with `REVIEW_ROOT`). Approve or
reject each mark; every decision is appended to `phase1/decisions.jsonl` and
`corrected.musicxml` is regenerated. When the structure is right, freeze it (the
UI button, or the CLI):

```sh
python3 bin/review_apply.py freeze --run runs/score/p1-4   # → phase2/base.musicxml
```

### 4. Phase 2 — notes (AI, then UI)

```sh
python3 bin/review_ai.py run --run runs/score/p1-4 --phase 2 --tag n1 --jobs 3   # one call per measure stack
python3 bin/review_ai.py promote --run runs/score/p1-4 --phase 2 --tag n1        # → phase2/marks.json
```

Review again in the UI. For a wrong proposal, reject it and request a new one with
a hint (the UI runs `review_ai.py repropose`), or mark it "needs manual fix".

### 5. Export → MuseScore

```sh
python3 bin/review_export.py --run runs/score/p1-4
```

writes `manual-todo.md` (what is left to fix by hand), `report.json` and
`report.md` (approval rates by category). Open `corrected.musicxml` in MuseScore
and work through `manual-todo.md`.

Details: [docs/specs/review-tool.md](docs/specs/review-tool.md) (design, measured
accuracy), [review-ai.md](docs/specs/review-ai.md) (AI harness),
[review-data-cells.md](docs/specs/review-data-cells.md) /
[review-data-marks.md](docs/specs/review-data-marks.md) (file formats),
[reviewer/README.md](reviewer/README.md) (UI).

## Measured AI review accuracy

Measured on page 1 of the validated score with Sonnet (details in
[docs/specs/review-tool.md](docs/specs/review-tool.md) §8):

- **Structure (phase 1)**, 3 systems: detection 100% (8/8 wrong cells), false
  marks 0%, proposals exactly right 100%.
- **Notes (phase 2)**, 13 measure stacks (26 wrong / 26 correct cells), with the
  adopted "verify" prompt: detection 100%, false marks 3.8%, proposals exactly
  right 88.5%. Repeated runs vary by ±1–2 cells. The ground truth was itself
  produced by Claude and adjudicated, not checked by a person; the real measure
  is the approval rate in the UI.

## Audiveris findings

These notes come from transcribing the validation score (35 scanned pages, JBIG2
bitonal, no text layer) and apply to Audiveris 5.11.

### The dropped-measure bug (and the patch for it)

Stock Audiveris 5.11 loses whole measures from the MusicXML. It is not an OMR
failure — the measures are present and consistent in the `.omr`; they are
discarded during export:

- `PartwiseBuilder.WedgeIterators` sorts a measure's hairpins by time offset.
- A measure whose rhythm could not be resolved leaves its chords with a **null**
  time offset, and the comparator dereferences it — `NullPointerException`.
- `processMeasure` catches every exception by **removing the measure** from the
  output, so one unplaceable hairpin costs every note in that bar.

The log names each casualty: `Error visiting Measure{#2P3} in {Page#1.1}`. Those
lines correspond exactly to the holes reported by `tools/check_alignment.py`.

`patches/0001-wedge-null-timeoffset.patch` skips the unplaceable hairpin instead
of the measure. Build and install it alongside the stock app with:

```sh
omr/build-patched-audiveris.sh                       # → ~/Applications/Audiveris-patched.app
APP=~/Applications/Audiveris-patched.app DPI=600 \
  omr/pdf2musicxml.sh scoredata/score.pdf output/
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
removes the failure mode outright. With the patched 600 DPI build, all four
movements came out with identical measure counts in every part and zero export
failures — but within a measure, notes and rests are still missed or misread
(in movement 1, 298 of 527 measures still do not fill their meter). That
residual error is what the AI review is for.

### Accuracy of the OMR itself

Pages 1-4 of movement 1 (264 measure/part cells) were checked cell by cell
against the page images for pitch, beat position and duration: only 101 of the
264 cells matched the print. A set of experimental recognition patches (not included here; being proposed
upstream as pull requests to Audiveris) raised the share of cells whose durations fill the bar from 37.5% to 58.5% on
those pages, fixing 74 of 271 discrepancies while introducing 9 new ones.

### Checking the output

OMR output looks plausible even where it is wrong, so check it mechanically
before trusting it:

```sh
python3 tools/check_alignment.py 'output/*.musicxml'          # do the parts line up?
python3 tools/find_barline_errors.py output/score.musicxml    # where exactly do they not?
```

`check_alignment.py` answers the question that matters when the parts get stacked
into chords: do all parts agree on how many measures there are, and from which
measure do they stop agreeing? **How much a hole costs depends on the reader**:

- **By measure number** (music21 and anything that looks up `measure(n)`): a hole
  is just one voice missing from that bar. The parts stay in step.
- **By position** (OpenSheetMusicDisplay): OSMD walks each part's measure list by
  index and never reads the `number` attribute, and stops the whole read as soon
  as any one part runs out. So a single hole puts that part **permanently one bar
  out of step**, and the score is **truncated to the shortest part**.

This is why the export patch matters more than any recognition tuning: it makes
the measure sequences identical, which is the condition OSMD (and the review UI)
needs.

`find_barline_errors.py` localises the cause. Every part of a system shares the
same barlines, so the parts' measure-width sequences should match; where one part
is short an entry, Audiveris merged two measures by missing a barline. It reports
each such spot as page / system / measure / part.

More stdlib-only scripts in `tools/` support cell-level verification against the
page images:

```sh
python3 tools/dump_mxl.py out.musicxml dump/          # per page/system/measure/part event dump with OK/UNDERFULL/OVERFULL
python3 tools/compare_mxl.py ref.musicxml test.musicxml --measures 66   # which (part, measure) cells differ
python3 tools/detect_systems.py render/page-1.png     # system y-ranges of a 300 dpi page render
python3 tools/crop_systems.py render/ crops/ 1:3 2:4  # crop each system (and L/R halves) for reading
```

### Fixing recognition errors in Audiveris

To fix the OMR itself, open the `.omr` in the Audiveris GUI, correct the symbols
in place, and re-export (`open -a ~/Applications/Audiveris.app output/score.omr`).
Corrections made there survive the next re-export, unlike hand edits to the
MusicXML.

### Notes

- **The OCR model must be the legacy-capable one.** Audiveris drives Tesseract in
  legacy engine mode, so `eng.traineddata` has to come from `tesseract-ocr/tessdata`
  (~22 MB). The LSTM-only `tessdata_fast` / `tessdata_best` builds fail with
  `Could not initialize TessBaseAPI languages: eng in legacy mode`, and the
  symptom is silent: transcription still succeeds, it just yields no text at all.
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

## License

The code in this repository is released under the [MIT License](LICENSE).

Exception: the files under `patches/` modify Audiveris and are licensed under
AGPL-3.0, like Audiveris itself (see `patches/README.md`).

The score itself (the source PDF, page images, OMR output, review runs and any
transcribed measures) is not part of this repository and is excluded via
`.gitignore`. Audiveris is a separate AGPL-3.0 project and is not bundled here;
`omr/setup-audiveris.sh` / `omr/build-patched-audiveris.sh` fetch and build it.
