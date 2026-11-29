#!/usr/bin/env bash
# Upload a backup over the deployed database, replacing it.
#
#   ./scripts/restore.sh backups/finance-2026-11-29.db
#
set -euo pipefail
cd "$(dirname "$0")/.."

APP="${FLY_APP:-finance-tracker}"
SRC="${1:?usage: restore.sh <backup.db>}"
[ -f "$SRC" ] || { echo "No such file: $SRC" >&2; exit 1; }

echo "This REPLACES the live database on $APP with $SRC."
read -r -p "Type the app name to confirm: " confirm
[ "$confirm" = "$APP" ] || { echo "Aborted."; exit 1; }

fly ssh sftp shell --app "$APP" <<EOF
put $SRC /data/finance.db
EOF
echo "Restored. Restarting…"
fly apps restart "$APP"
