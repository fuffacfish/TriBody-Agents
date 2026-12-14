#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${TRIBODY_PYTHON:-python3}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Error: Python 3.10+ is required. Set TRIBODY_PYTHON=/path/to/python3 if needed." >&2
  exit 1
fi

"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "Error: Python 3.10+ is required." >&2
  exit 1
}

cd "$ROOT"
"$PYTHON_BIN" -m tribody init
echo "TriBody workspace initialized in ${TRIBODY_HOME:-$ROOT/data}."
echo "Run 'bash scripts/start.sh --demo' for instant 3D preview, or 'bash scripts/start.sh' for live mode."
