#!/usr/bin/env bash
# Assemble the static site served by GitHub Pages.
#
# Mirrors the layout the FastAPI server uses (page at the root, assets under
# static/), so one index.html works in both places.
set -euo pipefail
cd "$(dirname "$0")/.."

OUT="${1:-site}"
mkdir -p "$OUT/static"

cp web/index.html "$OUT/index.html"
cp web/manifest.webmanifest "$OUT/manifest.webmanifest"
cp web/app.js web/local.js web/local-portfolio.js web/local-dca.js \
   web/local-agent.js web/local-api.js web/styles.css "$OUT/static/"
cp web/icon.svg web/icon-192.png web/icon-512.png web/icon-maskable.png "$OUT/static/"

# Static hosting has no backend, so skip the probe and start in local mode.
python3 - "$OUT/index.html" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1])
html = p.read_text()
marker = '<script src="static/local.js"></script>'
assert marker in html, "index.html layout changed; update build-site.sh"
html = html.replace(marker, '<script>window.FINANCE_LOCAL = true;</script>\n' + marker)
p.write_text(html)
PY

# Placeholder so the app has something to read before the first price run.
[ -f "$OUT/prices.json" ] || echo '{"generated_at":null,"quotes":{}}' > "$OUT/prices.json"

# Stop Pages running the output through Jekyll.
touch "$OUT/.nojekyll"

echo "Built $OUT:"
find "$OUT" -type f | sort | sed 's/^/  /'
