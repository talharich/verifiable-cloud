#!/usr/bin/env bash
# Keep a copy of a VM's serial console (our vc-startup / vc-worker / vc-shutdown lines only) on the laptop,
# so the boot evidence is saved BEFORE anything stops or deletes the VM. Free (read-only gcloud call).
#   infra/gcp/serial_watch.sh VM OUT [SECONDS]   refresh OUT every SECONDS (default 10) until VM is deleted
#                                               or the script is killed; run it detached
# Serial output is kept across stop/start, so OUT shows every boot. Any redis:// password is masked again
# here, and lines mentioning an auth key or password are dropped, so OUT holds no secret.
set -uo pipefail
source "$(dirname "$0")/../lib.sh"; load_env
VM="${1:?usage: serial_watch.sh VM OUT [SECONDS]}"; OUT="${2:?usage: serial_watch.sh VM OUT [SECONDS]}"; EVERY="${3:-10}"
echo $$ >"$OUT.pid"
trap 'rm -f "$OUT.pid"; exit 0' TERM INT
while gc compute instances describe "$VM" --zone="$ZONE" --format='value(status)' >/dev/null 2>&1; do
  gc compute instances get-serial-port-output "$VM" --zone="$ZONE" 2>/dev/null \
    | grep -E 'vc-startup:|vc-worker:|vc-shutdown:' \
    | grep -viE 'authkey|password' \
    | sed -E 's#(redis://)[^@ ]*@#\1***@#g' >"$OUT.tmp" && [[ -s "$OUT.tmp" ]] && mv "$OUT.tmp" "$OUT"
  sleep "$EVERY" & wait $!
done
rm -f "$OUT.tmp" "$OUT.pid"
