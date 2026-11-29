#!/usr/bin/env sh
set -eu
probe_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$probe_dir/probe.py" "$@"
