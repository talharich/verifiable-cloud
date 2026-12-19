#!/usr/bin/env bash
# Start infra/gcp/serial_watch.sh for every new VM of a pool, so each VM's boot/worker/shutdown serial lines
# are saved on the laptop before the autoscaler deletes it. Free (read-only gcloud calls). Run detached.
#   infra/gcp/serial_watch_pool.sh PREFIX OUTBASE [SECONDS]
#     PREFIX   VM name prefix, e.g. vc-public-
#     OUTBASE  per-VM file is OUTBASE_<vm>.log, e.g. infra/results/scaledown_live_stub_serial
#   stop: kill the pid in OUTBASE.pool.pid (the per-VM watchers end by themselves when their VM is deleted)
set -uo pipefail
source "$(dirname "$0")/../lib.sh"; load_env
PREFIX="${1:?usage: serial_watch_pool.sh PREFIX OUTBASE [SECONDS]}"; OUTBASE="${2:?OUTBASE}"; EVERY="${3:-10}"
echo $$ >"$OUTBASE.pool.pid"
trap 'rm -f "$OUTBASE.pool.pid"; exit 0' TERM INT
declare -A seen=()
while true; do
  for vm in $(gc compute instances list --filter="name~'^${PREFIX}'" --format='value(name)' 2>/dev/null); do
    [[ -n "${seen[$vm]:-}" ]] && continue
    seen[$vm]=1
    nohup "$INFRA_DIR/gcp/serial_watch.sh" "$vm" "${OUTBASE}_${vm}.log" 3 >/dev/null 2>&1 &
    echo "$(date '+%H:%M:%S') watching $vm -> ${OUTBASE}_${vm}.log"
  done
  sleep "$EVERY" & wait $!
done
