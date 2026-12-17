#!/usr/bin/env bash
# Integration issue 18: a task can run twice (BLMOVE + the watchdog's requeue), so prove, join and finalize
# must be idempotent. One job through Redis + the mock control plane, like e2e.sh, and then:
#   1. every prove, join and finalize message is pushed a SECOND time (same message, same task_id, as a
#      requeue does): the second run must report "skipped_existing": true and take under 1 s;
#   2. corrupted outputs must be redone, not trusted: a flipped byte in rcpt/0.bin, a truncated rcpt/0.bin,
#      a flipped byte in the root join receipt and in the final receipt, and (real mode only; dev-mode fake
#      receipts are all identical) segment 1's receipt copied over segment 0's. Each is pushed again: the
#      result must NOT be skipped, and one more push must then skip (the rewritten output is valid);
#   3. the final receipt still verifies with vc-verify.
# Usage: worker/tests/idempotent.sh dev|real [loops=400] [po2=19] [pool=private]
#   dev = RISC0_DEV_MODE=1 (FAKE receipts: tests the logic only). Results: real -> bench/results/,
#   dev -> worker/results/dev/ (idempotent_tasks.csv + logs/). Env: SKIP_BUILD=1, PROGRAMS_JSON, MOCK_PORT.
set -uo pipefail
MODE="${1:-}"; LOOPS="${2:-400}"; PO2="${3:-19}"; POOL="${4:-private}"
[[ "$MODE" == dev || "$MODE" == real ]] || { echo "usage: $0 dev|real [loops] [po2] [pool]" >&2; exit 2; }
REPO="$(cd "$(dirname "$0")/../.." && pwd)"; W="$REPO/worker"
source "$HOME/.cargo/env" 2>/dev/null || true; export PATH="$HOME/.risc0/bin:$PATH"
if [[ "$MODE" == dev ]]; then export RISC0_DEV_MODE=1; RESULTS="$W/results/dev"; else unset RISC0_DEV_MODE; RESULTS="$REPO/bench/results"; fi
STAMP="$(date +%Y%m%d-%H%M%S)"; JOB="j_idem_${MODE}_${STAMP}"; K="$POOL/jobs/$JOB"
RUN_DIR="$W/.blobs/idem-$STAMP"; mkdir -p "$RUN_DIR" "$RESULTS/logs"
export BLOB_DIR="$RUN_DIR/blobs" PROGRAMS_JSON="${PROGRAMS_JSON:-$REPO/guests/programs.json}"
MOCK_LOG="$RUN_DIR/mock_results.jsonl"; : > "$MOCK_LOG"; PORT="${MOCK_PORT:-18082}"; export CONTROL_URL="http://127.0.0.1:$PORT"
WID="idem-$MODE-worker"; WLOG="$RESULTS/logs/idempotent_${MODE}_worker_$STAMP.log"; PIDS=()
cleanup() { for p in "${PIDS[@]:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null; done; }
fail() { echo "IDEMPOTENT FAIL: $*" >&2; cleanup; exit 1; }
trap cleanup EXIT
blob_put() { "$W/target/release/vc-blob" put "$1" "$2" >/dev/null || fail "vc-blob put $1"; }
blob_get() { "$W/target/release/vc-blob" get "$1" "$2" >/dev/null || fail "vc-blob get $1"; }

echo "== idempotent $MODE | job $JOB | loops=$LOOPS po2=$PO2 pool=$POOL"
redis-cli ping >/dev/null 2>&1 || redis-server --daemonize yes >/dev/null; sleep 0.3
if [[ "${SKIP_BUILD:-}" != 1 ]]; then (cd "$W" && cargo build --release --bins) || fail build; fi
python3 -I "$W/tests/mock_control.py" "$PORT" "$MOCK_LOG" > "$RUN_DIR/mock.log" 2>&1 & PIDS+=($!); sleep 0.5
redis-cli DEL "processing:$WID" >/dev/null
"$W/target/release/vc-worker" --pool "$POOL" --id "$WID" > "$WLOG" 2>&1 & WPID=$!; PIDS+=($WPID); sleep 1
kill -0 $WPID 2>/dev/null || { cat "$WLOG"; fail "worker did not start"; }

python3 -I -c "import struct,sys; open(sys.argv[1],'wb').write(struct.pack('<I', int(sys.argv[2])))" "$RUN_DIR/in.bin" "$LOOPS"
KEY_JSON=""
if [[ "$POOL" != public ]]; then
  KEY="$(head -c 32 /dev/urandom | base64 -w0)"; KEY_JSON=", \"enc_key_b64\": \"$KEY\""
  "$W/target/release/vc-crypt" enc "$KEY" "$RUN_DIR/in.bin" "$RUN_DIR/in.enc" >/dev/null || fail encrypt; blob_put "$K/input.bin" "$RUN_DIR/in.enc"
else blob_put "$K/input.bin" "$RUN_DIR/in.bin"; fi

N=0
declare -A MSG
mk() { N=$((N+1)); TID="t_${STAMP}_$N"; MSG[$TID]="{\"task_id\": \"$TID\", \"job_id\": \"$JOB\", \"kind\": \"$1\", \"pool\": \"$POOL\", \"program\": \"hash_loop\"$2}"; }
push() { redis-cli RPUSH "q:$POOL" "${MSG[$1]}" >/dev/null || fail "RPUSH"; }
# wait_n <tid> <n>: wait until the mock has received n results for tid; prints the n-th as JSON
wait_n() {
  local t=0; until [[ "$(grep -c "\"task_id\": \"$1\"" "$MOCK_LOG")" -ge "$2" ]]; do
    sleep 0.2; t=$((t+1)); kill -0 $WPID 2>/dev/null || { tail -20 "$WLOG"; fail "worker died during $1"; }
    [[ $t -lt 432000 ]] || fail "timeout $1"; done
  grep "\"task_id\": \"$1\"" "$MOCK_LOG" | sed -n "${2}p"
}
ROWS="$RUN_DIR/rows.csv"; : > "$ROWS"
# run <tid> <n> <label> <expect: work|skip>  -> pushes the message again, waits, checks, records a row
run() {
  push "$1"; local r; r="$(wait_n "$1" "$2")"
  python3 -I - "$r" "$3" "$4" "$ROWS" <<'PY' || fail "$3: unexpected result"
import json, sys
r, label, want, rows = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
secs = r["ended_at"] - r["started_at"]; skipped = r.get("skipped_existing") is True
print(f"   {label:34s} {secs:9.3f}s  status={r['status']} skipped_existing={r.get('skipped_existing')}")
ok = r["status"] == "ok" and (skipped if want == "skip" else "skipped_existing" not in r)
if want == "skip": ok = ok and secs < 1.0
open(rows, "a").write(f"{label},{want},{r['status']},{skipped},{secs:.3f}\n")
sys.exit(0 if ok else 1)
PY
}
flip() { blob_get "$1" "$RUN_DIR/x.bin"; python3 -I -c "import sys; p=sys.argv[1]; b=bytearray(open(p,'rb').read()); b[len(b)//2]^=0x5a; open(p,'wb').write(b)" "$RUN_DIR/x.bin"; blob_put "$1" "$RUN_DIR/x.bin"; }
trunc() { blob_get "$1" "$RUN_DIR/x.bin"; head -c $(( $(stat -c %s "$RUN_DIR/x.bin") / 2 )) "$RUN_DIR/x.bin" > "$RUN_DIR/y.bin"; blob_put "$1" "$RUN_DIR/y.bin"; }

T0=$(date +%s.%N)
mk execute ", \"input_key\": \"$K/input.bin\", \"output_key\": \"$K/journal.bin\", \"segment_po2\": $PO2$KEY_JSON"; E=$TID; push $E
SEGS="$(wait_n $E 1 | python3 -I -c 'import json,sys; r=json.loads(sys.stdin.read()); assert r["status"]=="ok", r; print(r["segments"])')" || fail execute
echo "   execute: $SEGS segments"
PROVE=(); for ((i=0; i<SEGS; i++)); do mk prove ", \"segment_key\": \"$K/seg/$i.bin\", \"output_key\": \"$K/rcpt/$i.bin\"$KEY_JSON"; PROVE+=($TID); done
for ((i=0; i<SEGS; i++)); do run ${PROVE[$i]} 1 "prove $i" work; run ${PROVE[$i]} 2 "prove $i again" skip; done
key_of() { local a="${1%%:*}" b="${1##*:}"; [[ "$a" == "$b" ]] && echo "$K/rcpt/$a.bin" || echo "$K/rcpt/$a-$b.bin"; }
LEVEL=(); for ((i=0; i<SEGS; i++)); do LEVEL+=("$i:$i"); done; LASTJOIN=""
while [[ ${#LEVEL[@]} -gt 1 ]]; do
  NEXT=()
  for ((i=0; i<${#LEVEL[@]}; i+=2)); do
    if (( i+1 < ${#LEVEL[@]} )); then L="${LEVEL[$i]}"; R="${LEVEL[$((i+1))]}"; M="${L%%:*}:${R##*:}"
      mk join ", \"left_key\": \"$(key_of "$L")\", \"right_key\": \"$(key_of "$R")\", \"output_key\": \"$(key_of "$M")\""
      run $TID 1 "join $M" work; run $TID 2 "join $M again" skip; LASTJOIN=$TID; NEXT+=("$M")
    else NEXT+=("${LEVEL[$i]}"); fi
  done; LEVEL=("${NEXT[@]}")
done
ROOT="$(key_of "${LEVEL[0]}")"
mk finalize ", \"input_key\": \"$ROOT\", \"output_key\": \"$K/receipt.bin\""; F=$TID
run $F 1 "finalize" work; run $F 2 "finalize again" skip
T1=$(date +%s.%N)

echo "   -- corrupted outputs must be redone (then skipped once valid again)"
P0=${PROVE[0]}; n0=2
flip "$K/rcpt/0.bin";  run $P0 $((n0+1)) "prove 0 after flipped byte" work; run $P0 $((n0+2)) "prove 0 again" skip; n0=$((n0+2))
trunc "$K/rcpt/0.bin"; run $P0 $((n0+1)) "prove 0 after truncation" work;   run $P0 $((n0+2)) "prove 0 again" skip; n0=$((n0+2))
if [[ "$MODE" == real && $SEGS -ge 2 ]]; then
  blob_get "$K/rcpt/1.bin" "$RUN_DIR/r1.bin"; blob_put "$K/rcpt/0.bin" "$RUN_DIR/r1.bin"
  run $P0 $((n0+1)) "prove 0 holding segment 1's receipt" work; run $P0 $((n0+2)) "prove 0 again" skip; n0=$((n0+2))
fi
if [[ -n "$LASTJOIN" ]]; then flip "$ROOT"; run $LASTJOIN 3 "root join after flipped byte" work; run $LASTJOIN 4 "root join again" skip; fi
flip "$K/receipt.bin"; run $F 3 "finalize after flipped byte" work; run $F 4 "finalize again" skip
grep -c "exists but is not valid" "$WLOG" | sed 's/^/   worker log: "exists but is not valid" lines: /'

blob_get "$K/receipt.bin" "$RUN_DIR/receipt.bin"
VOUT="$("$W/target/release/vc-verify" "$RUN_DIR/receipt.bin" --program hash_loop 2>&1)"; VRC=$?
echo "$VOUT" | sed 's/^/   vc-verify | /'
[[ $VRC -eq 0 ]] && echo "$VOUT" | grep -q '^VALID' && echo "$VOUT" | grep -qF "\"loops\":$LOOPS" || fail "final receipt does not verify"
[[ "$(redis-cli LLEN "processing:$WID")" == 0 ]] || fail "processing:$WID not empty"
kill -TERM $WPID; wait $WPID || fail "worker exit code"

CSV="$RESULTS/idempotent_tasks.csv"
[[ -f "$CSV" ]] || echo "mode,job,loops,chunk_po2,pool,step,expected,status,skipped_existing,seconds" > "$CSV"
sed "s/^/$MODE,$JOB,$LOOPS,$PO2,$POOL,/" "$ROWS" >> "$CSV"
python3 -I -c 'import sys; a=sys.argv; print(f"== IDEMPOTENT PASS ({a[1]}): {a[2]} segments; first pass + repeats {float(a[4])-float(a[3]):.1f}s; rows in {a[5]}")' "$MODE" "$SEGS" "$T0" "$T1" "$CSV"
