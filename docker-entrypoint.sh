#!/usr/bin/env bash
# Volumes mount root-owned, so take ownership before dropping to the app user.
set -euo pipefail

DB_DIR="$(dirname "${FINANCE_DB:-/data/finance.db}")"
mkdir -p "$DB_DIR"
chown -R app:app "$DB_DIR"

exec gosu app "$@"
