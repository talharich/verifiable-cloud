#!/usr/bin/env bash
# Usage: ./sweep.sh dev|real      (optional: PO2=19 ./sweep.sh real)
# Rows: real -> bench/results/day1_hashloop.csv; dev (fake proofs) -> worker/results/dev/day1_hashloop.csv
# (the host picks the file from its mode; bench/results/ is for real proofs only).
set -u
MODE="${1:-}"
if [[ "$MODE" != "dev" && "$MODE" != "real" ]]; then
  echo "usage: $0 dev|real" >&2; exit 1
fi
PO2="${PO2:-20}"
LOOPS=(200 800 1700 3500)

cd "$(dirname "$0")"
source "$HOME/.cargo/env" 2>/dev/null || true
export PATH="$HOME/.risc0/bin:$PATH"

cargo build --release || { echo "build failed" >&2; exit 1; }

N=${#LOOPS[@]}
i=0
for L in "${LOOPS[@]}"; do
  i=$((i+1))
  echo "=== run $i of $N: mode=$MODE loops=$L po2=$PO2 ($(date '+%H:%M:%S')) ==="
  if [[ "$MODE" == "dev" ]]; then
    RISC0_DEV_MODE=1 ./target/release/host "$L" "$PO2"
  else
    env -u RISC0_DEV_MODE ./target/release/host "$L" "$PO2"
  fi
  rc=$?
  [[ $rc -ne 0 ]] && echo "!!! run $i (loops=$L po2=$PO2) FAILED with exit code $rc"
done
echo "=== sweep done ($(date '+%H:%M:%S')) ==="
