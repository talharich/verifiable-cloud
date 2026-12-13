#!/usr/bin/env bash
# End-to-end test of vc-worker for ONE hash-loop job, driven through Redis like the control plane:
#   execute -> prove (each segment) -> join (binary tree) -> finalize
# against the mock control server (worker/tests/mock_control.py). Then checks that:
#   - every task reported status "ok" to POST /tasks/{id}/done
#   - the final receipt verifies with vc-verify (VALID) and decodes to the right loop count
#   - the heartbeat key worker:<id> existed while running, and is gone after SIGTERM
#   - the worker exits cleanly on SIGTERM
#
# Usage: worker/tests/e2e.sh dev|real [loops=400] [po2=19] [pool=private]
#   po2 is sent as the execute task's segment_po2 (contract addition 6). Use 19 on the laptop:
#   real proving at 20 runs out of memory here (7.6 GB WSL). po2=default leaves the field out, so
#   the worker's default (19) is used.
#   dev  : RISC0_DEV_MODE=1 (fake receipts; tests plumbing only)
#   real : real proofs (slow; run it with nohup)
# Results (integration issue 15): real -> bench/results/e2e_tasks.csv + bench/results/logs/;
#   dev -> worker/results/dev/e2e_tasks.csv + worker/results/dev/logs/ (bench/results/ is real proofs only).
# Env: SKIP_BUILD=1 to skip cargo build.
#      BLOB_BACKEND=s3 (with S3_ENDPOINT, S3_BUCKET, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) runs the
#      same job against S3/MinIO instead of a local folder; the script itself reads and writes blobs
#      through vc-blob, so it uses the same backend code as the worker.
#      ADMIN_REDIS_URL (default redis://127.0.0.1:6379/0): the Redis this script uses as the control plane
#      (push tasks, read heartbeats); REDIS_URL (default = ADMIN_REDIS_URL) is what the worker logs in with,
#      e.g. a per-pool ACL user (issue 17). E2E_WORKER_ID (default e2e-<mode>-worker) sets the worker id.
#      PROGRAM=<name in programs.json> (default hash_loop) with INPUT_FILE=<raw guest input> (needed for
#      any other program; loops is then ignored) and EXPECT=<text vc-verify's output must contain>.
set -uo pipefail
MODE="${1:-}"; LOOPS="${2:-400}"; PO2="${3:-19}"; POOL="${4:-private}"
PROGRAM="${PROGRAM:-hash_loop}"; INPUT_FILE="${INPUT_FILE:-}"
if [[ "$PROGRAM" != hash_loop ]]; then
  [[ -n "$INPUT_FILE" && -n "${EXPECT:-}" ]] || { echo "PROGRAM=$PROGRAM needs INPUT_FILE and EXPECT" >&2; exit 2; }
  LOOPS="n/a"
fi
EXPECT="${EXPECT:-\"loops\":$LOOPS}"
PO2_JSON=""; [[ "$PO2" == default ]] || PO2_JSON=", \"segment_po2\": $PO2"
[[ "$MODE" == dev || "$MODE" == real ]] || { echo "usage: $0 dev|real [loops] [po2] [pool]" >&2; exit 2; }

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
W="$REPO/worker"
source "$HOME/.cargo/env" 2>/dev/null || true
export PATH="$HOME/.risc0/bin:$PATH"
if [[ "$MODE" == dev ]]; then export RISC0_DEV_MODE=1; else unset RISC0_DEV_MODE; fi

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKEND="${BLOB_BACKEND:-local}"
JOB="j_e2e_${MODE}_${STAMP}"; [[ "$PROGRAM" == hash_loop ]] || JOB="j_e2e_${PROGRAM}_${MODE}_${STAMP}"
[[ "$BACKEND" == local ]] || JOB="${JOB/j_e2e_/j_e2e_${BACKEND}_}"
RUN_DIR="$W/.blobs/e2e-$STAMP"; mkdir -p "$RUN_DIR"
export BLOB_DIR="$RUN_DIR/blobs"
export PROGRAMS_JSON="${PROGRAMS_JSON:-$REPO/guests/programs.json}"   # e.g. guests/programs.local.json for a local build
if [[ "$MODE" == real ]]; then RESULTS="$REPO/bench/results"; else RESULTS="$REPO/worker/results/dev"; fi
LOGDIR="$RESULTS/logs"; mkdir -p "$LOGDIR"
MOCK_LOG="$RUN_DIR/mock_results.jsonl"; : > "$MOCK_LOG"
PORT="${MOCK_PORT:-18080}"
export CONTROL_URL="http://127.0.0.1:$PORT"
WID="${E2E_WORKER_ID:-e2e-$MODE-worker}"
ADMIN_REDIS_URL="${ADMIN_REDIS_URL:-redis://127.0.0.1:6379/0}"; export REDIS_URL="${REDIS_URL:-$ADMIN_REDIS_URL}"
rc() { redis-cli -u "$ADMIN_REDIS_URL" --no-auth-warning "$@"; }
PIDS=()
fail() { echo "E2E FAIL: $*" >&2; cleanup; exit 1; }
cleanup() { for p in "${PIDS[@]:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null; done; }
trap cleanup EXIT

BLOBS_DESC="$BLOB_DIR"; [[ "$BACKEND" == local ]] || BLOBS_DESC="$BACKEND ${S3_ENDPOINT:-?}/${S3_BUCKET:-?}"
echo "== e2e $MODE | program $PROGRAM | job $JOB | loops=$LOOPS po2=$PO2 pool=$POOL | blobs $BLOBS_DESC"
blob_put() { "$W/target/release/vc-blob" put "$1" "$2" || fail "vc-blob put $1"; }   # blob_put <key> <file>
blob_get() { "$W/target/release/vc-blob" get "$1" "$2" || fail "vc-blob get $1"; }   # blob_get <key> <file>

# 0. prerequisites
if [[ "$ADMIN_REDIS_URL" == redis://127.0.0.1:6379/0 ]]; then rc ping >/dev/null 2>&1 || redis-server --daemonize yes >/dev/null; fi
sleep 0.5; [[ "$(rc ping)" == PONG ]] || fail "redis not reachable at ADMIN_REDIS_URL"
if [[ "${SKIP_BUILD:-}" != 1 ]]; then (cd "$W" && cargo build --release --bins) || fail "build"; fi
[[ -f "$PROGRAMS_JSON" ]] || "$W/scripts/make_programs_json.sh" || fail "programs.json"
grep -q "\"$PROGRAM\"" "$PROGRAMS_JSON" || fail "$PROGRAM missing from programs.json"

# 1. mock control plane + worker
python3 -I "$W/tests/mock_control.py" "$PORT" "$MOCK_LOG" > "$RUN_DIR/mock.log" 2>&1 & PIDS+=($!)
sleep 0.5
# Issue 8 (dev runs only): a task left in processing:<id> by an earlier, killed run with the same id
# must be put back on the queue at startup and handled (this one is malformed, so it reports "error").
LEFTOVER="t_${STAMP}_leftover"
rc DEL "processing:$WID" >/dev/null
[[ "$MODE" == dev ]] && rc RPUSH "processing:$WID" "{\"task_id\": \"$LEFTOVER\", \"kind\": \"left over\"}" >/dev/null
WLOG="$LOGDIR/e2e_${MODE}_worker_$STAMP.log"
"$W/target/release/vc-worker" --pool "$POOL" --id "$WID" > "$WLOG" 2>&1 & WPID=$!; PIDS+=($WPID)
sleep 1; kill -0 $WPID 2>/dev/null || { cat "$WLOG"; fail "worker did not start"; }

if [[ "$MODE" == dev ]]; then
  for i in $(seq 1 20); do grep -q "\"task_id\": \"$LEFTOVER\"" "$MOCK_LOG" && break; sleep 0.5; done
  grep -q "\"task_id\": \"$LEFTOVER\", \"status\": \"error\"" "$MOCK_LOG" || fail "leftover task in processing:$WID was not requeued and reported"
  sed -i "/$LEFTOVER/d" "$MOCK_LOG"
  echo "   startup: leftover task in processing:$WID was requeued and handled"
fi

# 2. job input + per-job key (non-public pools encrypt segments)
if [[ -n "$INPUT_FILE" ]]; then
  cp "$INPUT_FILE" "$RUN_DIR/in.bin" || fail "INPUT_FILE"
else
  python3 -I -c "import struct,sys; open(sys.argv[1]+'/in.bin','wb').write(struct.pack('<I', int(sys.argv[2])))" "$RUN_DIR" "$LOOPS"
fi
KEY_JSON=""
if [[ "$POOL" != public ]]; then
  # contract addition 7: high/medium inputs are encrypted with the per-job key, same format as segments
  KEY="$(head -c 32 /dev/urandom | base64 -w0)"; KEY_JSON=", \"enc_key_b64\": \"$KEY\""
  "$W/target/release/vc-crypt" enc "$KEY" "$RUN_DIR/in.bin" "$RUN_DIR/in.enc" || fail "encrypt input"
  blob_put "$POOL/jobs/$JOB/input.bin" "$RUN_DIR/in.enc"
else
  blob_put "$POOL/jobs/$JOB/input.bin" "$RUN_DIR/in.bin"
fi

N=0
push() { # push <kind> <extra json fields>  -> sets TID (not run in a subshell, so N keeps counting)
  N=$((N+1)); TID="t_${STAMP}_$N"
  rc RPUSH "q:$POOL" "{\"task_id\": \"$TID\", \"job_id\": \"$JOB\", \"kind\": \"$1\", \"pool\": \"$POOL\", \"program\": \"$PROGRAM\"$2}" >/dev/null || fail "redis RPUSH"
}
wait_task() { # wait_task <task id> [timeout s]  -> waits for the mock to receive its result, fails on error
  local tid="$1" t=0 limit="${2:-86400}"
  until grep -q "\"task_id\": \"$tid\"" "$MOCK_LOG"; do
    sleep 1; t=$((t+1))
    kill -0 $WPID 2>/dev/null || { tail -20 "$WLOG"; fail "worker died during $tid"; }
    [[ $t -lt $limit ]] || fail "timeout waiting for $tid"
  done
  local st; st="$(grep "\"task_id\": \"$tid\"" "$MOCK_LOG" | python3 -I -c "import json,sys; print(json.loads(sys.stdin.readline())['status'])")"
  [[ "$st" == ok ]] || { grep "\"task_id\": \"$tid\"" "$MOCK_LOG"; fail "task $tid status $st"; }
}

T0=$(date +%s.%N)
# 3. execute
push execute ", \"input_key\": \"$POOL/jobs/$JOB/input.bin\", \"output_key\": \"$POOL/jobs/$JOB/seg/\"$PO2_JSON$KEY_JSON"
wait_task "$TID"
SEGS=$(grep "\"task_id\": \"$TID\"" "$MOCK_LOG" | python3 -I -c "import json,sys; print(json.loads(sys.stdin.readline())['segments'])")
echo "   execute ok: $SEGS segments"
HB="$(rc GET "worker:$WID")"; [[ -n "$HB" ]] || fail "no heartbeat at worker:$WID"
echo "   heartbeat: $HB"

# 4. prove each segment (pushed together; a pool of workers would take them in parallel)
TIDS=()
for ((i=0; i<SEGS; i++)); do
  push prove ", \"segment_key\": \"$POOL/jobs/$JOB/seg/$i.bin\", \"output_key\": \"$POOL/jobs/$JOB/rcpt/$i.bin\"$KEY_JSON"; TIDS+=("$TID")
done
for t in "${TIDS[@]}"; do wait_task "$t"; done
echo "   prove ok: $SEGS segments proven + lifted"

# 5. binary-tree join: leaves rcpt/i.bin; joined ranges rcpt/a-b.bin
LEVEL=(); for ((i=0; i<SEGS; i++)); do LEVEL+=("$i:$i"); done
key_of() { local a="${1%%:*}" b="${1##*:}"; if [[ "$a" == "$b" ]]; then echo "$POOL/jobs/$JOB/rcpt/$a.bin"; else echo "$POOL/jobs/$JOB/rcpt/$a-$b.bin"; fi; }
while [[ ${#LEVEL[@]} -gt 1 ]]; do
  NEXT=(); TIDS=()
  for ((i=0; i<${#LEVEL[@]}; i+=2)); do
    if (( i+1 < ${#LEVEL[@]} )); then
      L="${LEVEL[$i]}"; R="${LEVEL[$((i+1))]}"; M="${L%%:*}:${R##*:}"
      push join ", \"left_key\": \"$(key_of "$L")\", \"right_key\": \"$(key_of "$R")\", \"output_key\": \"$(key_of "$M")\""; TIDS+=("$TID")
      NEXT+=("$M")
    else
      NEXT+=("${LEVEL[$i]}")
    fi
  done
  for t in "${TIDS[@]}"; do wait_task "$t"; done
  echo "   join level ok: ${NEXT[*]}"
  LEVEL=("${NEXT[@]}")
done
ROOT="$(key_of "${LEVEL[0]}")"

# 6. finalize
push finalize ", \"input_key\": \"$ROOT\", \"output_key\": \"$POOL/jobs/$JOB/receipt.bin\""
wait_task "$TID"
T1=$(date +%s.%N)
echo "   finalize ok -> $POOL/jobs/$JOB/receipt.bin"

# 6b. contract addition 9: every result says whether the worker ran in dev mode (fake receipts)
python3 -I - "$MOCK_LOG" "$MODE" <<'PY' || fail "dev_mode field missing or wrong in a task result"
import json, sys
want = sys.argv[2] == "dev"
rows = [json.loads(l) for l in open(sys.argv[1])]
bad = [r["task_id"] for r in rows if r.get("dev_mode") is not want]
sys.exit(1 if bad or not rows else 0)
PY
echo "   every task result has dev_mode=$([[ $MODE == dev ]] && echo true || echo false)"

# 6c. contracts addition 12 (issue 16): keys start with the pool. Every reported output_key is under
# <pool>/jobs/ (the mock checks it), the worker's own journal is at <pool>/jobs/<job>/journal.bin, and
# nothing was written at the old pool-less jobs/<job>/ path.
python3 -I -c 'import json,sys; rows=[json.loads(l) for l in open(sys.argv[1])]; sys.exit(0 if rows and all(r.get("_key_in_pool") for r in rows) else 1)' "$MOCK_LOG" \
  || fail "a result's output_key is not under $POOL/jobs/"
blob_get "$POOL/jobs/$JOB/journal.bin" "$RUN_DIR/journal.bin"
if [[ "$BACKEND" == local && -e "$BLOB_DIR/jobs" ]]; then fail "something was written under the pool-less $BLOB_DIR/jobs/"; fi
echo "   every key is under $POOL/jobs/$JOB/ (worker-built segments + journal included)"

# 7. independent check with vc-verify
blob_get "$POOL/jobs/$JOB/receipt.bin" "$RUN_DIR/receipt.bin"
VOUT="$("$W/target/release/vc-verify" "$RUN_DIR/receipt.bin" --program "$PROGRAM" 2>&1)"; VRC=$?
echo "$VOUT" | sed 's/^/   vc-verify | /'
[[ $VRC -eq 0 ]] && echo "$VOUT" | grep -q '^VALID' || fail "vc-verify did not say VALID"
echo "$VOUT" | grep -qF "$EXPECT" || fail "decoded output does not contain $EXPECT"
if [[ "$POOL" != public ]]; then
  # segments at rest must not be plaintext bincode: a Segment blob starts with its u32 index (0 for seg 0)
  blob_get "$POOL/jobs/$JOB/seg/0.bin" "$RUN_DIR/seg0.bin"
  python3 -I - "$RUN_DIR/seg0.bin" <<'PY' || fail "segment 0 does not look encrypted"
import sys; b = open(sys.argv[1], 'rb').read()
sys.exit(0 if b[:4] != b'\x00\x00\x00\x00' else 1)
PY
  echo "   segments at rest are encrypted (AES-256-GCM)"
fi

[[ "$(rc LLEN "processing:$WID")" == 0 ]] || fail "processing:$WID is not empty after every task was reported"
echo "   processing:$WID is empty (every taken task was removed after its result)"

# 8. clean shutdown on SIGTERM
kill -TERM $WPID
for i in $(seq 1 15); do kill -0 $WPID 2>/dev/null || break; sleep 1; done
kill -0 $WPID 2>/dev/null && fail "worker still running 15 s after SIGTERM"
wait $WPID; WRC=$?
grep -q "stopped cleanly" "$WLOG" || fail "worker log has no clean-stop line"
[[ -z "$(rc GET "worker:$WID")" ]] || fail "heartbeat key still present after shutdown"
[[ $WRC -eq 0 ]] || fail "worker exit code $WRC"
echo "   SIGTERM: worker exited 0, heartbeat key removed"

# 9. per-task timings from what the mock received (contract 3 started_at/ended_at)
CSV="$RESULTS/e2e_tasks.csv"
python3 -I - "$MOCK_LOG" "$CSV" "$MODE" "$JOB" "$LOOPS" "$PO2" "$POOL" <<'PY'
import json, os, sys
log, csv, mode, job, loops, po2, pool = sys.argv[1:]
rows = [json.loads(l) for l in open(log)]
new = not os.path.exists(csv)
with open(csv, "a") as f:
    if new:
        f.write("mode,job,loops,chunk_po2,pool,task_id,kind_hint,seconds,output_key,status\n")
    for r in rows:
        kind = "execute" if r.get("segments") is not None else ("finalize" if str(r.get("output_key","")).endswith("receipt.bin") else ("join" if "-" in str(r.get("output_key","")).rsplit("/",1)[-1] else "prove"))
        f.write(f"{mode},{job},{loops},{po2},{pool},{r['task_id']},{kind},{r['ended_at']-r['started_at']:.3f},{r.get('output_key')},{r['status']}\n")
        print(f"   {kind:8s} {r['task_id']:28s} {r['ended_at']-r['started_at']:9.2f}s  {r.get('output_key')}")
PY
python3 -I -c 'import sys; a=sys.argv; print(f"== E2E PASS ({a[1]}): {a[2]} segments, wall time {float(a[4])-float(a[3]):.1f}s, receipt {a[5]} bytes")' \
  "$MODE" "$SEGS" "$T0" "$T1" "$(stat -c %s "$RUN_DIR/receipt.bin")"
