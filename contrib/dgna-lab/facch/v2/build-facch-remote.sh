#!/usr/bin/env bash
set -euo pipefail
LAB=/home/claude/tetra-callsign-lab/20261128-01a220e2
export PATH=/home/claude/.cargo/bin:$PATH
export CARGO_TARGET_DIR=/tmp/tpi-local-target
export CARGO_BUILD_JOBS=2
export CARGO_NET_OFFLINE=true
cd "$LAB/source-dgna-facch"
exec > >(tee "$LAB/build-facch.log") 2>&1
trap 'code=$?; echo "$code" > "$LAB/build-facch.exit"' EXIT
cargo test --release --locked --offline -p tetra-entities --lib --test test_dgna_affiliation --test test_dgna_lab --test test_tpi_dinfo_llc --test test_tpi_facch --test test_circuit_activity --test test_umac_bs
cargo build --release --locked --offline -p bluestation-bs
install -m 0755 "$CARGO_TARGET_DIR/release/bluestation-bs" "$LAB/bluestation-bs-dgna-facch"
sha256sum "$LAB/bluestation-bs-dgna-facch"
