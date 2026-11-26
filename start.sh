#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PORT="${PORT:-19940}" BIND_ADDRESS="${BIND_ADDRESS:-127.0.0.1}"
exec "${STAGESPLICE_PYTHON:-python3}" app.py
