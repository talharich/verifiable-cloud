#!/usr/bin/env bash
# LAPTOP PREVIEW, NOT FINAL E5. Final E5 numbers come from the cloud machines.
#
# Segment-size preview: the same hash-loop job (LOOPS, default 400) proven for real with the Day 1
# host at chunk size po2 18, 19 and 20, RUNS (default 3) times each. Raw rows go to
# bench/results/e5_laptop_preview_runs.csv; medians per po2 to bench/results/e5_laptop_preview.csv.
# If a po2 runs out of memory (kernel OOM kill), its remaining repeats are skipped and recorded.
# Always real proofs (RISC0_DEV_MODE is unset below), so every file it writes is in bench/results/ and
# every row has mode=real (bench/results/ is for real proofs only; dev-mode data goes to worker/results/dev/).
#
# Usage: nohup bench/e5_laptop_preview.sh > bench/results/logs/e5_laptop_preview.log 2>&1 &
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="$REPO/guests/hashloop/target/release/host"
RAW="$REPO/bench/results/e5_laptop_preview_runs.csv"
OUT="$REPO/bench/results/e5_laptop_preview.csv"
STATUS="$REPO/bench/results/e5_laptop_preview_status.csv"
LOOPS="${LOOPS:-400}"; RUNS="${RUNS:-3}"; PO2S=(${PO2S:-18 19 20})
export PATH="$HOME/.risc0/bin:$PATH"; unset RISC0_DEV_MODE
[[ -x "$HOST" ]] || { echo "build guests/hashloop first" >&2; exit 1; }

echo "== LAPTOP PREVIEW, NOT FINAL E5 | loops=$LOOPS runs=$RUNS po2=${PO2S[*]} | $(date '+%F %T')"
[[ -f "$STATUS" ]] || echo "mode,label,loops,chunk_po2,run,status,detail" > "$STATUS"
total=$(( ${#PO2S[@]} * RUNS )); n=0
for P in "${PO2S[@]}"; do
  for ((r=1; r<=RUNS; r++)); do
    n=$((n+1))
    echo "=== run $n of $total: po2=$P repeat $r ($(date +%T)) ==="
    oom_before=$(dmesg 2>/dev/null | grep -c 'Out of memory: Killed process')
    HASHLOOP_CSV="$RAW" "$HOST" "$LOOPS" "$P" 2>&1 | tr '\r' '\n' | grep -vE '^[|/\\-] proving'
    rc=${PIPESTATUS[0]}
    oom_after=$(dmesg 2>/dev/null | grep -c 'Out of memory: Killed process')
    if [[ $rc -eq 0 ]]; then
      echo "real,laptop preview not final E5,$LOOPS,$P,$r,ok," >> "$STATUS"
    elif [[ $oom_after -gt $oom_before ]]; then
      echo "!!! po2=$P repeat $r: out of memory (kernel OOM kill). Skipping the remaining repeats at po2=$P."
      echo "real,laptop preview not final E5,$LOOPS,$P,$r,failed,out of memory (kernel OOM kill)" >> "$STATUS"
      for ((s=r+1; s<=RUNS; s++)); do echo "real,laptop preview not final E5,$LOOPS,$P,$s,skipped,po2 $P already ran out of memory" >> "$STATUS"; n=$((n+1)); done
      break
    else
      echo "!!! po2=$P repeat $r failed with exit code $rc"
      echo "real,laptop preview not final E5,$LOOPS,$P,$r,failed,exit code $rc" >> "$STATUS"
    fi
  done
done

python3 -I - "$RAW" "$OUT" "$LOOPS" <<'PY'
import csv, statistics, sys
raw, out, loops = sys.argv[1], sys.argv[2], sys.argv[3]
rows = [r for r in csv.DictReader(open(raw)) if r["mode"] == "real" and r["loops"] == loops]
by = {}
for r in rows:
    by.setdefault(r["chunk_po2"], []).append(r)
cols = ["proof_s", "check_ms", "proof_kb", "peak_ram_mb"]
with open(out, "w") as f:
    f.write("mode,label,loops,chunk_po2,runs,chunks,total_cycles,median_proof_s,median_check_ms,median_proof_kb,median_peak_ram_mb,min_proof_s,max_proof_s\n")
    for p in sorted(by, key=int):
        rs = by[p]
        med = {c: statistics.median(float(r[c]) for r in rs) for c in cols}
        ps = [float(r["proof_s"]) for r in rs]
        f.write(f"real,laptop preview not final E5,{loops},{p},{len(rs)},{rs[0]['chunks']},{rs[0]['total_cycles']},"
                f"{med['proof_s']:.2f},{med['check_ms']:.2f},{med['proof_kb']:.1f},{med['peak_ram_mb']:.0f},{min(ps):.2f},{max(ps):.2f}\n")
print(open(out).read())
PY
echo "== done $(date '+%F %T') (LAPTOP PREVIEW, NOT FINAL E5)"
