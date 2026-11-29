#!/usr/bin/env sh
set -eu
lab_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$lab_dir/labctl.py" "${1:-status}"
