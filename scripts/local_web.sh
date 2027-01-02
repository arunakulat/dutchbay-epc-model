#!/usr/bin/env bash
# Run the web service on this Mac: local_web.sh set-login | start | status | stop
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${DUTCHBAY_VENV:-/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv}"
if [[ ! -x "${VENV}/bin/python" ]]; then
  echo "Governed Python not found at ${VENV}/bin/python" >&2
  echo "Set DUTCHBAY_VENV to the governed DutchBay_EPC_Model Python 3.12 .venv." >&2
  exit 1
fi
cd "$ROOT"
export PYTHONPATH="$ROOT"
exec "${VENV}/bin/python" -B scripts/local_web_service.py "$@"
