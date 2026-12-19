#!/usr/bin/env bash
# Local rehearsal of the demo: Redis + control API + FAKE workers (control/fake_worker.py: they prove
# nothing and every job they touch is marked dev_mode/fake). For the real demo, use compose / GCP workers
# and open the same console.
#
#   control/demo_local.sh up            start (PRIV=1 CONF=2 PUB=3 workers, SPEED=0.1 => tasks 10x faster)
#   control/demo_local.sh add public    one more public worker (manual scaling)
#   control/demo_local.sh kill public   kill -9 one busy (else any) public worker: its task is requeued
#                                       by the lease watchdog within ~20 s (failure recovery)
#   control/demo_local.sh restart-api   restart the control plane (jobs and queues survive)
#   control/demo_local.sh status | down
# Then open http://localhost:${PORT:-8000}/ui/  (dashboard + receipt verifier: http://localhost:8501)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
PORT=${PORT:-8000}; SPEED=${SPEED:-0.1}
DIR=control/.demo; mkdir -p "$DIR/workers"
export VC_API_URL="http://localhost:$PORT"

start_api() {
  setsid nohup $PY -m uvicorn control.main:app --host 0.0.0.0 --port "$PORT" >"$DIR/api.log" 2>&1 &
  echo $! >"$DIR/api.pid"
  for _ in $(seq 50); do curl -sf "$VC_API_URL/api/overview" >/dev/null && return 0; sleep 0.2; done
  echo "control API did not start; see $DIR/api.log" >&2; exit 1
}
add_worker() {   # pool
  local n=1 id
  while [ -e "$DIR/workers/${1:0:4}-$n.pid" ]; do n=$((n + 1)); done
  id="${1:0:4}-$n"
  setsid nohup $PY -m control.fake_worker --pool "$1" --id "$id" --speed "$SPEED" >"$DIR/workers/$id.log" 2>&1 &
  echo $! >"$DIR/workers/$id.pid"; echo "started $id"
}
alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
start_dashboard() {   # Part 3's Streamlit dashboard (its verifier page is where the console's "Verify" links go)
  $PY -c "import streamlit" 2>/dev/null || { echo "dashboard skipped: .venv/bin/pip install -r infra/requirements.txt"; return 0; }
  CONTROL_API="$VC_API_URL" setsid nohup $PY -m streamlit run dashboard/app.py --server.port 8501 \
    --server.headless true --browser.gatherUsageStats false >"$DIR/dashboard.log" 2>&1 &
  echo $! >"$DIR/dashboard.pid"; echo "dashboard on http://localhost:8501 (verifier: /verifier)"
}

case "${1:-up}" in
  up)
    redis-cli ping >/dev/null 2>&1 || { redis-server --daemonize yes --save '' --appendonly no >/dev/null; sleep 0.5; }
    alive "$DIR/api.pid" || start_api
    alive "$DIR/dashboard.pid" || start_dashboard
    for i in $(seq "${PRIV:-1}"); do add_worker private; done
    for i in $(seq "${CONF:-2}"); do add_worker confidential; done
    for i in $(seq "${PUB:-3}"); do add_worker public; done
    echo "open http://localhost:$PORT/ui/   (fake workers: proofs are FAKE)";;
  add) add_worker "${2:?pool}";;
  kill)
    pool=${2:?pool}; victim=""
    busy=$(redis-cli --scan --pattern 'worker:*' | while read -r k; do redis-cli get "$k"; done \
           | grep "\"pool\": \"$pool\"" | grep '"busy"' | sed -n 's/.*"worker_id": "\([^"]*\)".*/\1/p' | head -1)
    [ -n "$busy" ] && [ -f "$DIR/workers/$busy.pid" ] && victim="$DIR/workers/$busy.pid"
    [ -z "$victim" ] && victim=$(ls "$DIR"/workers/"${pool:0:4}"-*.pid 2>/dev/null | head -1)
    [ -z "$victim" ] && { echo "no $pool worker to kill"; exit 1; }
    kill -9 "$(cat "$victim")" 2>/dev/null || true; rm -f "$victim"
    echo "killed $(basename "$victim" .pid)${busy:+ (it was busy)}: watch the event log for the requeue";;
  restart-api)
    alive "$DIR/api.pid" && kill "$(cat "$DIR/api.pid")"; sleep 1; start_api; echo "control API restarted";;
  status)
    alive "$DIR/api.pid" && echo "api: up ($VC_API_URL)" || echo "api: down"
    alive "$DIR/dashboard.pid" && echo "dashboard: up (http://localhost:8501)" || echo "dashboard: down"
    for f in "$DIR"/workers/*.pid; do [ -e "$f" ] || continue; alive "$f" && echo "$(basename "$f" .pid): up"; done;;
  down)
    for f in "$DIR"/workers/*.pid; do [ -e "$f" ] || continue; kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; done
    alive "$DIR/dashboard.pid" && kill "$(cat "$DIR/dashboard.pid")"; rm -f "$DIR/dashboard.pid"
    alive "$DIR/api.pid" && kill "$(cat "$DIR/api.pid")"; rm -f "$DIR/api.pid"; echo "stopped";;
  *) sed -n '2,13p' "$0"; exit 1;;
esac
