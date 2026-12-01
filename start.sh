#!/usr/bin/env sh
# Ancestry Map - start the local app and open it in your browser (macOS / Linux).
# Needs Python 3.9+ (no pip installs). Stop with Ctrl+C.
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then PY=python3
elif command -v python >/dev/null 2>&1; then PY=python
else
  echo "Python 3 is required: https://www.python.org/downloads/" >&2
  exit 1
fi
exec "$PY" scripts/serve_map.py --open "$@"
