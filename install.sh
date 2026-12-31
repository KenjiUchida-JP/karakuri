#!/bin/sh
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
if command -v uv >/dev/null 2>&1; then
    exec uv run --no-project --offline --no-config python -I -B "$base/install.py" "$@"
fi
exec python3 -I -B "$base/install.py" "$@"
