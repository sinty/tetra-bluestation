#!/bin/sh
set -eu
audit_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$audit_dir/audit_display_management.py" "$@"
