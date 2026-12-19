#!/usr/bin/env bash
# One command for the live demo: the stack + DemoBank + verifier dashboard + public tunnels, then ONE line to open.
#
#   infra/demo_up.sh real        REAL stack (infra/docker-compose.yml): Redis, MinIO, control API + console,
#                                1 real private worker (WORKER_IMAGE from infra/.env, RISC0_DEV_MODE unset = real proofs)
#   infra/demo_up.sh rehearsal   Eisha's control/demo_local.sh stack: FAKE workers, FAKE proofs (rehearsal only)
#   infra/demo_up.sh status      what is running, the link
#   infra/demo_up.sh down        stop everything THIS script started (tunnels, DemoBank, dashboard, then the stack)
#
# Both modes also start, on the laptop: DemoBank (demo/bank, port 8100, demo/bank/config.image.json = the image's
# vc-verify + programs.json, its own DB in infra/.run/demo_up/), the Streamlit dashboard (port 8501, receipt verifier)
# and two cloudflared quick tunnels (API :8000 and dashboard :8501; logs /tmp/vc-demo-tunnel-*.log).
#
# Public link lock (Eisha's control/public_guard.py, PR #14): through a tunnel the API only answers the console's own
# routes, with x-vc-token = VC_PUBLIC_TOKEN, and the browser only allows the Vercel page if its origin is in
# VC_CORS_ORIGINS. This script sets both: VC_CORS_ORIGINS=$CONSOLE_ORIGIN and a NEW random VC_PUBLIC_TOKEN each start
# (kept in infra/.run/demo_up/public_token, mode 0600; never written to infra/.env). The token is part of the link
# (?token=, the page removes it from the address bar): share the link like a password.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR"
CONSOLE_ORIGIN=${CONSOLE_ORIGIN:-https://verifiable-cloud-console.vercel.app}
ST="$INFRA_DIR/.run/demo_up"; mkdir -p "$ST"
TUN_API_LOG=/tmp/vc-demo-tunnel-api.log; TUN_DASH_LOG=/tmp/vc-demo-tunnel-dash.log
BANK_LOG=/tmp/vc-demo-bank.log; DASH_LOG=/tmp/vc-demo-dashboard.log
WAIT_S=${WAIT_S:-180}

alive() { [[ -f "$ST/$1.pid" ]] && kill -0 "$(cat "$ST/$1.pid")" 2>/dev/null; }
start_bg() {  # start_bg NAME LOG CMD...   (own session, so `down` can stop its whole process group)
  local name=$1 log=$2; shift 2
  alive "$name" && { echo "  $name already running (pid $(cat "$ST/$name.pid"))"; return 0; }
  setsid nohup "$@" >"$log" 2>&1 < /dev/null &
  echo $! >"$ST/$name.pid"; echo "  started $name (pid $!, log $log)"
}
stop_bg() {
  alive "$1" && { kill -- -"$(cat "$ST/$1.pid")" 2>/dev/null || kill "$(cat "$ST/$1.pid")" 2>/dev/null || true; echo "  stopped $1"; }
  rm -f "$ST/$1.pid"
}
compose_running() { (cd "$INFRA_DIR" && docker compose ps -q 2>/dev/null) | grep -q .; }
# quick-tunnel names are words joined by hyphens; this skips https://api.trycloudflare.com in cloudflared's own errors
tunnel_url() { grep -oE 'https://[a-z0-9]+(-[a-z0-9]+)+\.trycloudflare\.com' "$1" 2>/dev/null | head -1 || true; }
start_tunnel() {  # start_tunnel api|dash   (fresh log)
  local port=8000 log=$TUN_API_LOG; [[ $1 == dash ]] && { port=8501; log=$TUN_DASH_LOG; }
  rm -f "$log"; start_bg "tunnel_$1" "$log" cloudflared tunnel --edge-ip-version 4 --url "http://localhost:$port"
}
http_code() { curl -s -o /dev/null -m 8 -w '%{http_code}' "$@" || true; }
link() {
  echo "OPEN: $CONSOLE_ORIGIN/?api=$(cat "$ST/api_url")&dash=$(cat "$ST/dash_url")&token=$(cat "$ST/public_token")"
}

wait_ready() {  # live countdown until both tunnels answer through Cloudflare (API with the token)
  local t0=$SECONDS el api="" dash="" ca="-" cd_="-" tok; tok=$(cat "$ST/public_token")
  while :; do
    el=$((SECONDS - t0))
    [[ -n "$api" ]] || api=$(tunnel_url "$TUN_API_LOG")
    [[ -n "$dash" ]] || dash=$(tunnel_url "$TUN_DASH_LOG")
    # cloudflared exits if Cloudflare doesn't hand out a quick tunnel in time: start it again
    [[ -z "$api" ]] && ! alive tunnel_api && { echo; echo "  API tunnel exited without a URL ($(grep -o 'failed to [^:]*' "$TUN_API_LOG" | head -1)); restarting it"; start_tunnel api; }
    [[ -z "$dash" ]] && ! alive tunnel_dash && { echo; echo "  dashboard tunnel exited without a URL; restarting it"; start_tunnel dash; }
    [[ -n "$api" ]] && ca=$(http_code -H "x-vc-token: $tok" "$api/api/overview")
    [[ -n "$dash" ]] && cd_=$(http_code "$dash/")
    printf '\r  waiting for the tunnels: %3ds left | API tunnel %s -> /api/overview %s | dashboard tunnel %s -> %s   ' \
      $((WAIT_S - el)) "${api:+up}" "$ca" "${dash:+up}" "$cd_"
    if [[ "$ca" == 200 && "$cd_" == 200 ]]; then
      echo; echo "$api" >"$ST/api_url"; echo "$dash" >"$ST/dash_url"; return 0
    fi
    ((el >= WAIT_S)) && { echo; echo "TIMEOUT: tunnels not answering after ${WAIT_S}s; see $TUN_API_LOG $TUN_DASH_LOG" >&2; return 1; }
    sleep 3
  done
}

common_up() {  # DemoBank, dashboard, tunnels (after the API answers on :8000)
  local pyb=.venv/bin/python
  [[ -x infra/.run/vc/vc-verify && -f infra/.run/vc/programs.json ]] || infra/extract_verifier.sh >/dev/null
  # DemoBank with the image's verifier + IDs, its own DB for this session
  "$pyb" - "$ST/bank_config.json" "$ST/bank.db" <<'PY'
import json, os, sys
cfg = json.load(open("demo/bank/config.image.json"))
cfg.update(vc_verify=os.path.abspath("infra/.run/vc/vc-verify"), programs_json=os.path.abspath("infra/.run/vc/programs.json"),
           db=sys.argv[2])
json.dump(cfg, open(sys.argv[1], "w"), indent=1)
PY
  start_bg bank "$BANK_LOG" env BANK_CONFIG="$ST/bank_config.json" bash -c "cd demo/bank && exec ../../.venv/bin/uvicorn app:app --host 0.0.0.0 --port 8100"
  start_bg dashboard "$DASH_LOG" .venv/bin/streamlit run dashboard/app.py --server.port 8501 --server.headless true \
    --browser.gatherUsageStats false
  alive tunnel_api || start_tunnel api
  alive tunnel_dash || start_tunnel dash
  wait_ready
  echo; link
}

new_token() {
  ( umask 077; python3 -c "import secrets;print(secrets.token_urlsafe(24))" >"$ST/public_token" )
  export VC_PUBLIC_TOKEN; VC_PUBLIC_TOKEN=$(cat "$ST/public_token")
  export VC_CORS_ORIGINS="$CONSOLE_ORIGIN"
}

case "${1:-status}" in
  real)
    load_env
    [[ -f "$ST/mode" && "$(cat "$ST/mode")" != real ]] && { echo "rehearsal is running: infra/demo_up.sh down first" >&2; exit 1; }
    [[ "${RISC0_DEV_MODE:-0}" == 0 ]] || { echo "infra/.env has RISC0_DEV_MODE=$RISC0_DEV_MODE: real mode needs 0" >&2; exit 1; }
    unset RISC0_DEV_MODE   # compose then passes ${RISC0_DEV_MODE:-0} = 0 from infra/.env: real proofs
    docker info >/dev/null 2>&1 || { echo "Docker is not reachable" >&2; exit 1; }
    echo "=== REAL stack (real proofs), worker image $WORKER_IMAGE"
    free -h | awk 'NR==2{print "  RAM: "$7" available of "$2" (one real prove needs ~4.6 GiB)"}'
    echo real >"$ST/mode"
    new_token
    "$PY" infra/make_control_config.py >/dev/null
    (cd "$INFRA_DIR" && docker compose up -d --wait --scale worker=1 2>&1 | grep -E 'Error|error' || true)
    (cd "$INFRA_DIR" && docker compose ps --format '  {{.Service}}: {{.State}} {{.Health}}')
    dm=$(docker inspect vc-worker-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^RISC0_DEV_MODE=//p')
    [[ "${dm:-0}" == 0 ]] || { echo "worker has RISC0_DEV_MODE=$dm: refusing" >&2; exit 1; }
    echo "  worker vc-worker-1: RISC0_DEV_MODE=${dm:-unset} (real proofs)"
    common_up
    ;;
  rehearsal)
    [[ -f "$ST/mode" && "$(cat "$ST/mode")" != rehearsal ]] && { echo "real stack is running: infra/demo_up.sh down first" >&2; exit 1; }
    compose_running && { echo "the compose stack is up (it holds port 8000): infra/demo_up.sh down first" >&2; exit 1; }
    echo "=== REHEARSAL: FAKE workers (control/fake_worker.py), FAKE proofs. Never present its numbers as results."
    echo rehearsal >"$ST/mode"
    new_token
    PY=.venv/bin/python control/demo_local.sh up
    common_up
    echo "(REHEARSAL: proofs are FAKE)"
    ;;
  status)
    echo "mode: $(cat "$ST/mode" 2>/dev/null || echo none)"
    for n in tunnel_api tunnel_dash bank dashboard; do alive "$n" && echo "  $n: up (pid $(cat "$ST/$n.pid"))" || echo "  $n: down"; done
    [[ "$(cat "$ST/mode" 2>/dev/null)" == real ]] && (cd "$INFRA_DIR" && docker compose ps --format '  {{.Service}}: {{.State}} {{.Health}}')
    [[ "$(cat "$ST/mode" 2>/dev/null)" == rehearsal ]] && PY=.venv/bin/python control/demo_local.sh status | sed 's/^/  /'
    if [[ -f "$ST/api_url" ]]; then
      echo "  API through the tunnel: $(http_code -H "x-vc-token: $(cat "$ST/public_token")" "$(cat "$ST/api_url")/api/overview")"
      link
    fi
    ;;
  down)
    mode=$(cat "$ST/mode" 2>/dev/null || echo none)
    for n in tunnel_api tunnel_dash dashboard bank; do stop_bg "$n"; done
    case "$mode" in
      real) (cd "$INFRA_DIR" && docker compose down 2>&1 | grep -E 'Removed|Error' | sed 's/^/  /' || true) ;;
      rehearsal) PY=.venv/bin/python control/demo_local.sh down ;;
    esac
    rm -f "$ST/mode" "$ST/api_url" "$ST/dash_url" "$ST/public_token"
    echo "down (was: $mode)"
    ;;
  *) echo "usage: infra/demo_up.sh real|rehearsal|status|down" >&2; exit 2 ;;
esac
