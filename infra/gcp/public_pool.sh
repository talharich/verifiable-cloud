#!/usr/bin/env bash
# Public pool: Spot VMs in the managed instance group vc-public (0..PUBLIC_MAX_WORKERS).
#   public_pool.sh up          create a new instance template + the MIG at size 0 (free: no VMs yet)
#   public_pool.sh resize N    set the MIG to N VMs (BILLABLE when N > 0; asks first unless ASSUME_YES=1)
#   public_pool.sh status      MIG size + each VM's state
#   public_pool.sh down        delete the MIG (and its VMs) and every vc-public-tpl-* template
# Each VM boots Ubuntu 24.04, installs Docker + Tailscale, joins the tailnet as vc-pub-<id>,
# pulls $WORKER_IMAGE and runs it with --pool public against the laptop (LAPTOP_TS_IP).
set -euo pipefail
source "$(dirname "$0")/../lib.sh"; load_env
MIG=vc-public
VCPU="$(vcpus_of "$PUBLIC_MACHINE")"

mig_exists() { gc compute instance-groups managed describe "$MIG" --zone="$ZONE" --format='value(name)' >/dev/null 2>&1; }
target_size() { gc compute instance-groups managed describe "$MIG" --zone="$ZONE" --format='value(targetSize)'; }
conf_running_vcpus() {
  local n; n="$(gc compute instances list --filter="name~'^vc-conf-' AND status=RUNNING" --format='value(name)' | wc -l)"
  echo $((n * $(vcpus_of "$CONF_MACHINE")))
}

cmd_up() {
  require WORKER_IMAGE LAPTOP_TS_IP REDIS_PASSWORD_PUBLIC MINIO_SECRET_PUBLIC TS_AUTHKEY
  gc compute firewall-rules describe vc-tailscale-udp --format="value(name)" >/dev/null 2>&1 \
    || echo "WARNING: firewall rule vc-tailscale-udp missing (infra/gcp/firewall.sh up): Tailscale may relay via DERP" >&2
  [[ "$WORKER_IMAGE" != *"<user>"* ]] || { echo "replace <user> in WORKER_IMAGE in infra/.env" >&2; exit 1; }
  local tpl="vc-public-tpl-$(date +%Y%m%d-%H%M%S)"
  echo "== creating instance template $tpl ($PUBLIC_MACHINE, Spot, image $WORKER_IMAGE)"
  gc compute instance-templates create "$tpl" \
    --machine-type="$PUBLIC_MACHINE" \
    --provisioning-model=SPOT --instance-termination-action=STOP \
    --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
    --boot-disk-size=20GB --boot-disk-type=pd-balanced \
    --no-service-account --no-scopes \
    --labels=vc=public --tags=vc-worker \
    --metadata-from-file=startup-script="$INFRA_DIR/gcp/startup.sh",shutdown-script="$INFRA_DIR/gcp/shutdown.sh" \
    --metadata="$(vm_metadata public)" --format='value(name)'
  if mig_exists; then
    echo "== $MIG exists: switching it to $tpl (new VMs use it; size unchanged = $(target_size))"
    gc compute instance-groups managed set-instance-template "$MIG" --zone="$ZONE" --template="$tpl" >/dev/null
  else
    echo "== creating managed instance group $MIG at size 0 (no VMs, no cost yet)"
    gc compute instance-groups managed create "$MIG" --zone="$ZONE" --template="$tpl" \
      --size=0 --base-instance-name=vc-public --format='value(name)'
  fi
  cmd_status
}

cmd_resize() {
  local n="${1:?usage: public_pool.sh resize N}"
  [[ "$n" =~ ^[0-9]+$ ]] || { echo "N must be a number" >&2; exit 2; }
  ((n <= PUBLIC_MAX_WORKERS)) || { echo "N=$n is above PUBLIC_MAX_WORKERS=$PUBLIC_MAX_WORKERS" >&2; exit 1; }
  local cap=$((GLOBAL_CPU_CAP - 4)) conf; conf="$(conf_running_vcpus)"
  ((n * VCPU + conf <= cap)) || { echo "N=$n would use $((n*VCPU)) + $conf (confidential) vCPUs > $cap allowed" >&2; exit 1; }
  if ((n > 0)); then
    echo "This runs $n x $PUBLIC_MACHINE Spot VM(s): roughly \$$(awk "BEGIN{printf \"%.2f\", $n*${EST_PUBLIC_USD_PER_HOUR:-0.08}}")/hour (estimate) until resized to 0."
    confirm "Resize $MIG to $n?" || { echo "cancelled"; exit 1; }
  fi
  gc compute instance-groups managed resize "$MIG" --zone="$ZONE" --size="$n" --format='value(targetSize)' >/dev/null
  echo "== $MIG target size = $n"
}

cmd_status() {
  if ! mig_exists; then echo "$MIG: not created (run: public_pool.sh up)"; return; fi
  echo "$MIG: target size $(target_size) (max $PUBLIC_MAX_WORKERS), template $(gc compute instance-groups managed describe "$MIG" --zone="$ZONE" --format='value(instanceTemplate.basename())')"
  gc compute instance-groups managed list-instances "$MIG" --zone="$ZONE" \
    --format='table(name.basename():label=VM,instanceStatus:label=STATE,currentAction:label=ACTION)'
}

cmd_down() {
  if mig_exists; then
    echo "== deleting $MIG and its VMs"
    gc compute instance-groups managed delete "$MIG" --zone="$ZONE"
  fi
  local t
  for t in $(gc compute instance-templates list --filter="name~'^vc-public-tpl-'" --format='value(name)'); do
    echo "== deleting template $t"; gc compute instance-templates delete "$t"
  done
  echo "== public pool down"
}

case "${1:-}" in
  up) cmd_up ;;
  resize) shift; cmd_resize "$@" ;;
  status) cmd_status ;;
  down) cmd_down ;;
  *) echo "usage: $0 up|down|resize N|status" >&2; exit 2 ;;
esac
