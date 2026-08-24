#!/usr/bin/env bash
# Start the finance tracker. First run creates the venv and installs deps.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Creating virtualenv…"
  python3 -m venv .venv
  ./.venv/bin/pip install -q --upgrade pip
  ./.venv/bin/pip install -q -r requirements.txt
fi

PORT="${PORT:-8000}"
echo "Finance Tracker → http://127.0.0.1:${PORT}"
exec ./.venv/bin/uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "$PORT" "$@"
