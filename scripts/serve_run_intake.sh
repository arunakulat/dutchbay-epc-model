#!/usr/bin/env bash
# Start the guided run intake assistant (uses the governed Python 3.12 venv on the owner's Mac).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${DUTCHBAY_VENV:-/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv}"
if [[ ! -x "${VENV}/bin/python" ]]; then
  echo "Governed Python not found at ${VENV}/bin/python" >&2
  echo "Set DUTCHBAY_VENV to your DutchBay_EPC_Model .venv or create the checkout .venv." >&2
  exit 1
fi
cd "$ROOT"
exec "${VENV}/bin/python" scripts/run_intake.py serve "$@"
