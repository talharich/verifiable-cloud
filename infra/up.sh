#!/usr/bin/env bash
# Bring every pool up with one command.
#   infra/up.sh [--yes] [--no-conf] [--no-autoscaler] [--dry-run-autoscaler]
# 1. private pool: docker compose (redis, minio + bucket, control API, PRIVATE_WORKERS worker containers)
# 2. public pool: instance template + MIG vc-public at size 0 (free until the autoscaler grows it)
# 3. confidential pool: create vc-conf-1..N (BILLABLE), wait for its worker to come up once so the
#    image is pre-pulled, then STOP it; the autoscaler starts it when q:confidential has work
# 4. autoscaler in the background (log: infra/.run/autoscaler.log, stop with teardown.sh)
set -euo pipefail
source "$(dirname "$0")/lib.sh"; load_env
CONF=1; AUTOSCALER=1; AS_FLAGS=()
for a in "$@"; do
  case "$a" in
    --yes) export ASSUME_YES=1 ;;
    --no-conf) CONF=0 ;;
    --no-autoscaler) AUTOSCALER=0 ;;
    --dry-run-autoscaler) AS_FLAGS+=(--dry-run) ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done
mkdir -p "$INFRA_DIR/.run"

echo "=== 1/4 private pool (docker compose)"
docker info >/dev/null 2>&1 || { echo "Docker is not running (start Docker Desktop; WSL integration on)" >&2; exit 1; }
"$PY" "$INFRA_DIR/make_control_config.py"          # Eisha's config + this laptop's Redis/DB/blob values
(cd "$INFRA_DIR" && docker compose up -d --wait --scale worker="${PRIVATE_WORKERS:-2}")
(cd "$INFRA_DIR" && docker compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Health}}')

echo "=== 2/4 public pool (MIG vc-public, size 0)"
"$INFRA_DIR/gcp/public_pool.sh" up

if ((CONF)); then
  echo "=== 3/4 confidential pool"
  "$INFRA_DIR/gcp/confidential_pool.sh" up
  if "$INFRA_DIR/gcp/confidential_pool.sh" status | grep -q RUNNING; then
    "$PY" "$INFRA_DIR/wait_worker.py" vc-conf-1 --timeout 900 || echo "WARNING: confidential worker not seen; check: gcloud compute instances get-serial-port-output vc-conf-1 --zone $ZONE | grep vc-startup"
    echo "stopping it until there is confidential work (autoscaler starts it)"
    "$INFRA_DIR/gcp/confidential_pool.sh" stop
  fi
else
  echo "=== 3/4 confidential pool skipped (--no-conf)"
fi

if ((AUTOSCALER)); then
  echo "=== 4/4 autoscaler"
  if [[ -f "$INFRA_DIR/.run/autoscaler.pid" ]] && kill -0 "$(cat "$INFRA_DIR/.run/autoscaler.pid")" 2>/dev/null; then
    echo "already running (pid $(cat "$INFRA_DIR/.run/autoscaler.pid"))"
  else
    nohup "$PY" "$INFRA_DIR/autoscaler/autoscaler.py" "${AS_FLAGS[@]}" >>"$INFRA_DIR/.run/autoscaler.log" 2>&1 &
    echo $! >"$INFRA_DIR/.run/autoscaler.pid"
    echo "started (pid $!), log: infra/.run/autoscaler.log"
  fi
else
  echo "=== 4/4 autoscaler skipped"
fi
echo "=== up. Dashboard: .venv/bin/streamlit run dashboard/app.py  -> http://localhost:8501"
