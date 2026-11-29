#!/usr/bin/env bash
# Download the live SQLite database from the deployed app.
#
#   ./scripts/backup.sh                  # -> backups/finance-YYYY-MM-DD.db
#   ./scripts/backup.sh /path/to/out.db
#
set -euo pipefail
cd "$(dirname "$0")/.."

APP="${FLY_APP:-finance-tracker}"
DEST="${1:-backups/finance-$(date +%F).db}"
mkdir -p "$(dirname "$DEST")"

echo "Downloading /data/finance.db from $APP…"
fly ssh sftp get /data/finance.db "$DEST" --app "$APP"

if command -v sqlite3 >/dev/null 2>&1; then
  echo -n "Integrity check: "
  sqlite3 "$DEST" "PRAGMA integrity_check;"
fi
echo "Saved to $DEST ($(du -h "$DEST" | cut -f1))"
