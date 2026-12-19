#!/usr/bin/env bash
# Install Audiveris (OMR engine) and the OCR language data it needs, on macOS.
# Idempotent: re-running skips whatever is already in place.
set -euo pipefail

AUDIVERIS_VERSION="${AUDIVERIS_VERSION:-5.11.0}"
APP_DIR="${APP_DIR:-$HOME/Applications}"
APP="$APP_DIR/Audiveris.app"
TESSDATA_DIR="$HOME/Library/Application Support/AudiverisLtd/audiveris/tessdata"
# Audiveris drives Tesseract in legacy engine mode, so the language file must be
# the full model from tesseract-ocr/tessdata. The LSTM-only tessdata_fast and
# tessdata_best builds fail with "Could not initialize TessBaseAPI ... legacy mode".
TESSDATA_REPO="tesseract-ocr/tessdata"
OCR_LANGS="${OCR_LANGS:-eng}"

[[ "$(uname -s)" == "Darwin" ]] || { echo "This script targets macOS only." >&2; exit 1; }

case "$(uname -m)" in
  arm64)  ARCH_TAG="macosx-arm64" ;;
  x86_64) ARCH_TAG="macosx-x86_64" ;;
  *) echo "Unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac

fetch() { # fetch <url> <dest>
  if command -v curl >/dev/null 2>&1; then
    curl -fL --progress-bar -o "$2" "$1"
  else
    echo "curl is required to download $1" >&2; exit 1
  fi
}

install_app() {
  if [[ -x "$APP/Contents/MacOS/Audiveris" ]]; then
    echo "==> Audiveris already installed at $APP"
    return
  fi
  local dmg mnt
  dmg="$(mktemp -d)/Audiveris-$AUDIVERIS_VERSION-$ARCH_TAG.dmg"
  mnt="$(mktemp -d)/mnt"

  echo "==> Downloading Audiveris $AUDIVERIS_VERSION ($ARCH_TAG)"
  if command -v gh >/dev/null 2>&1; then
    gh release download "$AUDIVERIS_VERSION" --repo Audiveris/audiveris \
      --pattern "Audiveris-$AUDIVERIS_VERSION-$ARCH_TAG.dmg" --output "$dmg" --clobber
  else
    fetch "https://github.com/Audiveris/audiveris/releases/download/$AUDIVERIS_VERSION/Audiveris-$AUDIVERIS_VERSION-$ARCH_TAG.dmg" "$dmg"
  fi

  echo "==> Mounting disk image (auto-accepting the AGPL license prompt)"
  yes | PAGER=cat hdiutil attach "$dmg" -nobrowse -readonly -noautoopen -mountpoint "$mnt" >/dev/null
  trap 'hdiutil detach "$mnt" >/dev/null 2>&1 || true' EXIT

  echo "==> Installing to $APP"
  mkdir -p "$APP_DIR"
  ditto "$mnt/Audiveris.app" "$APP"
  hdiutil detach "$mnt" >/dev/null
  trap - EXIT

  # Read-only files inside the bundled JRE make xattr noisy but do not block launch.
  xattr -dr com.apple.quarantine "$APP" >/dev/null 2>&1 || true
}

install_tessdata() {
  mkdir -p "$TESSDATA_DIR"
  for lang in $OCR_LANGS; do
    local dest="$TESSDATA_DIR/$lang.traineddata"
    # tessdata_fast models are ~4 MB; the legacy-capable ones are ~15 MB and up.
    if [[ -f "$dest" ]] && [[ "$(stat -f%z "$dest")" -gt 10000000 ]]; then
      echo "==> OCR data '$lang' already present"
      continue
    fi
    echo "==> Downloading OCR language data '$lang'"
    if command -v gh >/dev/null 2>&1; then
      gh api -H "Accept: application/vnd.github.raw" \
        "repos/$TESSDATA_REPO/contents/$lang.traineddata" > "$dest.tmp"
    else
      fetch "https://github.com/$TESSDATA_REPO/raw/main/$lang.traineddata" "$dest.tmp"
    fi
    mv "$dest.tmp" "$dest"
  done
}

install_app
install_tessdata

echo
"$APP/Contents/MacOS/Audiveris" -version 2>&1 | grep -E 'Version:|OCR Engine:'
echo "Ready. Convert a score with: omr/pdf2musicxml.sh scoredata/your-score.pdf"
