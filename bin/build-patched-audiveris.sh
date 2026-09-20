#!/usr/bin/env bash
# Build Audiveris from source with the patches in patches/, and install the result
# as a SEPARATE app bundle so the stock install stays untouched.
#
#   bin/build-patched-audiveris.sh
#   APP=~/Applications/Audiveris-patched.app bin/pdf2musicxml.sh score.pdf out/
#
# Why: stock Audiveris 5.11 drops a whole measure from the MusicXML whenever a
# hairpin in it has no resolved time offset. See patches/ and the README.
set -euo pipefail

VERSION="${AUDIVERIS_VERSION:-5.11.0}"
JDK_VERSION="${JDK_VERSION:-temurin-25.0.4}"   # gradle.properties wants Java 25
SRC="${SRC:-$HOME/.cache/audiveris-src}"
STOCK="${STOCK:-$HOME/Applications/Audiveris.app}"
TARGET="${TARGET:-$HOME/Applications/Audiveris-patched.app}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

command -v mise >/dev/null || { echo "mise is required (brew install mise)" >&2; exit 1; }
[[ -d "$STOCK" ]] || { echo "Run bin/setup-audiveris.sh first — $STOCK is missing." >&2; exit 1; }

echo "==> Installing JDK $JDK_VERSION"
mise install "java@$JDK_VERSION"
JAVA_HOME="$(mise where "java@$JDK_VERSION")"
export JAVA_HOME PATH="$JAVA_HOME/bin:$PATH"

if [[ ! -d "$SRC/.git" ]]; then
  echo "==> Cloning Audiveris $VERSION"
  git clone --depth 1 --branch "$VERSION" https://github.com/Audiveris/audiveris.git "$SRC"
fi

echo "==> Applying patches"
git -C "$SRC" checkout -- .
for p in "$REPO"/patches/*.patch; do
  [[ -e "$p" ]] || continue
  echo "    $(basename "$p")"
  git -C "$SRC" apply "$p"
done

echo "==> Building"
(cd "$SRC" && ./gradlew :app:jar --console=plain -q)
JAR="$SRC/app/build/jar/audiveris.jar"
[[ -f "$JAR" ]] || { echo "Build produced no jar at $JAR" >&2; exit 1; }

echo "==> Installing to $TARGET"
# A transcription can run for hours; replacing the bundle underneath one would
# break it in ways that are tedious to diagnose.
if pgrep -f "$TARGET" >/dev/null 2>&1; then
  echo "A process is running from $TARGET — quit it before reinstalling." >&2
  exit 1
fi
rm -rf "$TARGET"
ditto "$STOCK" "$TARGET"
cp "$JAR" "$TARGET/Contents/app/audiveris.jar"

"$TARGET/Contents/MacOS/Audiveris" -version 2>&1 | grep -E 'Version:|OCR Engine:'
echo "Patched build ready. Use it with: APP=$TARGET bin/pdf2musicxml.sh ..."
