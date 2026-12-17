#!/usr/bin/env bash
# Confidential pool: CONF_MAX_WORKERS x CONF_MACHINE AMD SEV Confidential VMs named vc-conf-1..N.
# Cloud-side backstop: GCP itself stops each VM VM_MAX_RUN_DURATION (default 3h) after it last started, even if
# the laptop, the autoscaler or the gcloud login is gone. The timer restarts on every start (gcloud help).
# (Not possible for the public MIG: GCP refuses MIGs of Spot VMs with a run duration or DELETE action.)
#   confidential_pool.sh up       create the VM(s) (BILLABLE from boot; asks first unless ASSUME_YES=1)
#   confidential_pool.sh start    start stopped VM(s)  (BILLABLE)
#   confidential_pool.sh stop     stop them (no CPU cost while stopped; the 20 GB disk still costs a little)
#   confidential_pool.sh down     delete them
#   confidential_pool.sh status   state of each VM
# Same startup script as the public pool, run with --pool confidential.
set -euo pipefail
source "$(dirname "$0")/../lib.sh"; load_env
VCPU="$(vcpus_of "$CONF_MACHINE")"
names() { local i; for ((i = 1; i <= CONF_MAX_WORKERS; i++)); do echo "vc-conf-$i"; done; }
existing() { gc compute instances list --filter="name~'^vc-conf-'" --format='value(name)'; }

check_cap() {  # check_cap EXTRA_CONF_VMS
  local cap=$((GLOBAL_CPU_CAP - 4)) pub=0
  pub="$(gc compute instance-groups managed describe vc-public --zone="$ZONE" --format='value(targetSize)' 2>/dev/null || echo 0)"
  local running; running="$(gc compute instances list --filter="name~'^vc-conf-' AND status=RUNNING" --format='value(name)' | wc -l)"
  local total=$(( (${pub:-0}) * $(vcpus_of "$PUBLIC_MACHINE") + (running + $1) * VCPU ))
  ((total <= cap)) || { echo "would use $total vCPUs (public + confidential) > $cap allowed" >&2; exit 1; }
}

cost_note() { echo "This runs $1 x $CONF_MACHINE Confidential VM(s): roughly \$$(awk "BEGIN{printf \"%.2f\", $1*${EST_CONF_USD_PER_HOUR:-0.16}}")/hour (estimate) while running."; }

cmd_up() {
  require WORKER_IMAGE LAPTOP_TS_IP REDIS_PASSWORD_CONFIDENTIAL MINIO_SECRET_CONFIDENTIAL TS_AUTHKEY
  gc compute firewall-rules describe vc-tailscale-udp --format="value(name)" >/dev/null 2>&1 \
    || echo "WARNING: firewall rule vc-tailscale-udp missing (infra/gcp/firewall.sh up): Tailscale may relay via DERP" >&2
  local have todo=() n
  have="$(existing)"
  for n in $(names); do grep -qx "$n" <<<"$have" || todo+=("$n"); done
  if ((${#todo[@]} == 0)); then echo "all confidential VMs exist"; cmd_status; return; fi
  check_cap "${#todo[@]}"
  cost_note "${#todo[@]}"
  confirm "Create ${todo[*]}?" || { echo "cancelled"; exit 1; }
  gc compute instances create "${todo[@]}" --zone="$ZONE" \
    --machine-type="$CONF_MACHINE" \
    --confidential-compute-type=SEV --maintenance-policy=TERMINATE \
    --max-run-duration="${VM_MAX_RUN_DURATION:-3h}" --instance-termination-action=STOP \
    --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
    --boot-disk-size=20GB --boot-disk-type=pd-balanced \
    --no-service-account --no-scopes \
    --labels=vc=confidential --tags=vc-worker \
    --metadata-from-file=startup-script="$INFRA_DIR/gcp/startup.sh",shutdown-script="$INFRA_DIR/gcp/shutdown.sh" \
    --metadata="$(vm_metadata confidential)" --format='table(name,status)'
}

cmd_start() {
  local stopped
  stopped=($(gc compute instances list --filter="name~'^vc-conf-' AND status=TERMINATED" --format='value(name)'))
  ((${#stopped[@]})) || { echo "nothing stopped"; cmd_status; return; }
  check_cap "${#stopped[@]}"
  cost_note "${#stopped[@]}"
  confirm "Start ${stopped[*]}?" || { echo "cancelled"; exit 1; }
  gc compute instances start "${stopped[@]}" --zone="$ZONE"
}

cmd_stop() {
  local running
  running=($(gc compute instances list --filter="name~'^vc-conf-' AND status=RUNNING" --format='value(name)'))
  ((${#running[@]})) || { echo "nothing running"; return; }
  gc compute instances stop "${running[@]}" --zone="$ZONE"
}

cmd_down() {
  local all; all=($(existing))
  ((${#all[@]})) || { echo "no confidential VMs"; return; }
  gc compute instances delete "${all[@]}" --zone="$ZONE"
  echo "== confidential pool down"
}

cmd_status() {
  local all; all="$(existing)"
  [[ -n "$all" ]] || { echo "confidential pool: no VMs (run: confidential_pool.sh up)"; return; }
  gc compute instances list --filter="name~'^vc-conf-'" \
    --format='table(name:label=VM,status:label=STATE,machineType.basename():label=MACHINE,confidentialInstanceConfig.confidentialInstanceType:label=CONFIDENTIAL)'
}

case "${1:-}" in
  up) cmd_up ;; start) cmd_start ;; stop) cmd_stop ;; down) cmd_down ;; status) cmd_status ;;
  *) echo "usage: $0 up|start|stop|down|status" >&2; exit 2 ;;
esac
