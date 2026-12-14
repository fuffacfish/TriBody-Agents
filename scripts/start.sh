#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${TRIBODY_PYTHON:-python3}"

cd "$ROOT"
exec "$PYTHON_BIN" -m tribody serve "$@"
