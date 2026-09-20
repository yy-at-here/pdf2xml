#!/usr/bin/env bash
# Convert a PDF score to MusicXML with Audiveris, emitting both the compressed
# .mxl and an uncompressed .musicxml alongside it.
#
#   bin/pdf2musicxml.sh scoredata/korngold_quartet.pdf [output-dir]
#
# Set SHEETS to limit the pages processed, e.g. SHEETS="1 4-5".
# Set DPI to override the render resolution (see the note on DPI below).
set -euo pipefail

PDF="${1:?usage: pdf2musicxml.sh <input.pdf> [output-dir]}"
OUT="${2:-output}"
APP="${APP:-$HOME/Applications/Audiveris.app}"
BIN="$APP/Contents/MacOS/Audiveris"

# Audiveris renders PDFs at 300 DPI by default, which throws away detail when the
# embedded scan is finer than that, and leaves the staff interline below the ~25 px
# the engine works best at. Measured on 3 pages of korngold_quartet.pdf, counting
# measures whose durations do not fill the bar:
#
#   300 DPI -> interline 18 px -> 67.7% malformed
#   450 DPI -> interline 27 px -> 54.0% malformed   <- best
#   600 DPI -> interline 36 px -> 58.2% malformed
#
# So more resolution is not monotonically better: past the sweet spot it gets worse
# again. Re-measure with a different score before assuming 450 is right for it.
DPI="${DPI:-450}"

[[ -f "$PDF" ]] || { echo "No such file: $PDF" >&2; exit 1; }
[[ -x "$BIN" ]] || { echo "Audiveris not found at $APP — run bin/setup-audiveris.sh first." >&2; exit 1; }

mkdir -p "$OUT"

# An .omr left in the output folder is silently reused, so a re-run with new
# settings would re-export the OLD analysis and look like the settings did nothing.
book="$(basename "${PDF%.*}")"
if [[ -f "$OUT/$book.omr" ]]; then
  echo "Refusing to reuse the existing $OUT/$book.omr — Audiveris would skip re-analysis." >&2
  echo "Delete it, or pass a different output dir, to transcribe from scratch." >&2
  exit 1
fi

# -swap frees each sheet's memory once it is processed, which keeps large books
# within the bundled JVM's 8 GB heap.
# Note: do not add -force here; without an explicit -step it trips an NPE in
# Audiveris 5.11. Delete the stale .omr file instead to force a re-run.
args=(-batch -transcribe -export -swap -output "$OUT")
args+=(-constant "org.audiveris.omr.image.ImageLoading.pdfResolution=$DPI")
# Above 300 DPI a page exceeds the 20 M pixel default ceiling and the 120 s
# per-step budget; both would abort the sheet rather than slow it down.
args+=(-constant "org.audiveris.omr.step.LoadStep.maxPixelCount=0")
args+=(-constant "org.audiveris.omr.Main.sheetStepTimeOut=1800")
[[ -n "${SHEETS:-}" ]] && args+=(-sheets ${SHEETS})

echo "==> Transcribing $PDF"
"$BIN" "${args[@]}" -- "$PDF"

# Audiveris only writes the compressed .mxl. That container holds the very same
# MusicXML document, so unzip it rather than transcribing a second time.
shopt -s nullglob
for mxl in "$OUT"/*.mxl; do
  base="$(basename "${mxl%.mxl}")"
  inner="$(unzip -Z1 "$mxl" | grep -v '^META-INF/' | grep '\.xml$' | head -1)"
  [[ -n "$inner" ]] || { echo "No MusicXML found inside $mxl" >&2; continue; }
  unzip -p "$mxl" "$inner" > "$OUT/$base.musicxml"
  echo "==> Wrote $mxl and $OUT/$base.musicxml"
done
