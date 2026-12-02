#!/usr/bin/env bash
# Render docs/diagrams/*.mmd to SVG (next to each source) with mermaid-cli, using the system Chrome.
# Usage: scripts/render_diagrams.sh [--png OUTDIR]   (--png also writes PNG previews into OUTDIR)
set -euo pipefail
cd "$(dirname "$0")/.."

CHROME="${PUPPETEER_EXECUTABLE_PATH:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || true)}"
[ -n "$CHROME" ] || { echo "no Chrome/Chromium found; set PUPPETEER_EXECUTABLE_PATH" >&2; exit 1; }
export PUPPETEER_SKIP_DOWNLOAD=1 PUPPETEER_EXECUTABLE_PATH="$CHROME"

PNG_DIR=""
if [ "${1:-}" = "--png" ]; then PNG_DIR="${2:?--png needs a directory}"; mkdir -p "$PNG_DIR"; fi

MMDC=(npx -y @mermaid-js/mermaid-cli@11)
for src in docs/diagrams/*.mmd; do
  name="$(basename "$src" .mmd)"
  echo "rendering $name"
  "${MMDC[@]}" -q -b white -i "$src" -o "docs/diagrams/$name.svg"
  if [ -n "$PNG_DIR" ]; then
    "${MMDC[@]}" -q -b white -s 2 -i "$src" -o "$PNG_DIR/$name.png"
  fi
done
echo "done"
