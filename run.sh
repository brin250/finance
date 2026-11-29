#!/usr/bin/env bash
# Start the finance tracker. First run creates the venv and installs deps.
#
#   ./run.sh              # this computer only (http://127.0.0.1:8000)
#   ./run.sh --lan        # reachable from your phone on the same Wi-Fi
#
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"

if [ "${1:-}" = "--lan" ]; then
  HOST="0.0.0.0"
  shift
fi

if [ ! -d .venv ]; then
  echo "Creating virtualenv…"
  python3 -m venv .venv
  ./.venv/bin/pip install -q --upgrade pip
  ./.venv/bin/pip install -q -r requirements.txt
fi

if [ "$HOST" = "0.0.0.0" ]; then
  # Find the LAN address to type into the phone's browser.
  LAN_IP="$(
    { ipconfig getifaddr en0 2>/dev/null \
      || ipconfig getifaddr en1 2>/dev/null \
      || hostname -I 2>/dev/null | awk '{print $1}' \
      || true; } | head -1
  )"
  echo
  echo "  Finance Tracker"
  echo "  ───────────────────────────────────────────"
  echo "  This computer : http://127.0.0.1:${PORT}"
  [ -n "${LAN_IP:-}" ] && echo "  Your phone    : http://${LAN_IP}:${PORT}"
  echo "  ───────────────────────────────────────────"
  if [ -z "${FINANCE_PASSCODE:-}" ]; then
    echo
    echo "  WARNING: no passcode set, so anyone on this network can open"
    echo "  your finances. Restart with a passcode:"
    echo
    echo "      FINANCE_PASSCODE='choose-something' ./run.sh --lan"
  fi
  echo
else
  echo "Finance Tracker → http://127.0.0.1:${PORT}"
fi

exec ./.venv/bin/uvicorn app.main:app --host "$HOST" --port "$PORT" "$@"
