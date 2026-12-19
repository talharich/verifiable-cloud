#!/usr/bin/env bash
# Starts the local pieces the demo agent needs (backend "local"), all on 127.0.0.1:
#   pages server   :8200  python -m http.server over demo/agent/pages/ (the "web" the agent reads)
#   Redis          :6379  started only if not already running
#   mock control   :18180 worker/tests/mock_control.py (receives the worker's task results)
#   vc-worker             pool private, id agent-private-worker, blobs in demo/agent/.run/blobs
#   DemoBank       :8100  demo/bank (uvicorn), its own DB in demo/agent/.run/bank.db
# Usage: demo/agent/start_local.sh dev|real      (dev = RISC0_DEV_MODE=1: FAKE proofs, for the worker AND the bank)
# Stop:  demo/agent/stop_local.sh
set -euo pipefail
MODE="${1:-}"; [[ "$MODE" == dev || "$MODE" == real ]] || { echo "usage: $0 dev|real" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"; RUN="${AGENT_RUN_DIR:-$HERE/.run}"
[[ -f "$RUN/pids" ]] && { echo "already running (demo/agent/stop_local.sh first)" >&2; exit 1; }
mkdir -p "$RUN/blobs"; : > "$RUN/mock_results.jsonl"
BIN="$REPO/worker/target/release"
for b in vc-worker vc-blob vc-crypt vc-verify; do [[ -x "$BIN/$b" ]] || { echo "build the worker first: (cd worker && cargo build --release --bins)" >&2; exit 1; }; done
# Same programs.json for the worker, the bank and the agent's vc-verify: the local build's IDs if present.
PJ="${PROGRAMS_JSON:-$REPO/guests/programs.local.json}"; [[ -f "$PJ" ]] || PJ="$REPO/guests/programs.json"
if [[ "$MODE" == dev ]]; then export RISC0_DEV_MODE=1; else unset RISC0_DEV_MODE; fi
echo "$MODE" > "$RUN/mode"
PIDS=()

python3 -m http.server 8200 --bind 127.0.0.1 --directory "$HERE/pages" > "$RUN/pages.log" 2>&1 & PIDS+=($!)
redis-cli ping >/dev/null 2>&1 || redis-server --daemonize yes >/dev/null
redis-cli DEL q:private processing:agent-private-worker >/dev/null
python3 -I "$REPO/worker/tests/mock_control.py" 18180 "$RUN/mock_results.jsonl" > "$RUN/mock.log" 2>&1 & PIDS+=($!)
CONTROL_URL=http://127.0.0.1:18180 BLOB_BACKEND=local BLOB_DIR="$RUN/blobs" PROGRAMS_JSON="$PJ" \
  "$BIN/vc-worker" --pool private --id agent-private-worker > "$RUN/worker.log" 2>&1 & PIDS+=($!)
python3 - "$RUN/bank_config.json" "$REPO" "$PJ" "$RUN/bank.db" <<'PY'
import json, sys
out, repo, pj, db = sys.argv[1:]
cfg = json.load(open(f"{repo}/demo/bank/config.json"))          # certified hashes exactly as committed
cfg.update(vc_verify=f"{repo}/worker/target/release/vc-verify", programs_json=pj, db=db)
json.dump(cfg, open(out, "w"), indent=2)
PY
(cd "$REPO/demo/bank" && BANK_CONFIG="$RUN/bank_config.json" exec ../.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8100) > "$RUN/bank.log" 2>&1 & PIDS+=($!)
echo "${PIDS[*]}" > "$RUN/pids"

for i in $(seq 1 40); do curl -sf http://127.0.0.1:8100/accounts >/dev/null && curl -sf http://127.0.0.1:8200/honest.html >/dev/null && break; sleep 0.5; done
curl -sf http://127.0.0.1:8100/accounts >/dev/null || { tail -5 "$RUN/bank.log"; echo "DemoBank did not start" >&2; exit 1; }
grep -q "listening on q:private" "$RUN/worker.log" || { sleep 1; grep -q "listening on q:private" "$RUN/worker.log" || { cat "$RUN/worker.log"; echo "vc-worker did not start" >&2; exit 1; }; }
echo "local pieces up ($MODE$([[ $MODE == dev ]] && echo ': DEV MODE, FAKE proofs')): pages :8200, DemoBank :8100, vc-worker on q:private, mock control :18180"
echo "programs.json: $PJ"
