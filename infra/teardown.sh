#!/usr/bin/env bash
# Delete everything billable this project created, then prove what is left.
#   infra/teardown.sh [--local]     --local also runs `docker compose down` on the laptop
# Order: disarm the kill switch, stop the autoscaler (so it can't scale back up), delete MIG vc-public + templates,
# delete every vc-* VM in any zone, then list every billable resource still in the project.
set -uo pipefail
source "$(dirname "$0")/lib.sh"; load_env

# kill switch first (unless it is the one running this teardown), so it can't fire later
[[ "${VC_KILL_SWITCH_FIRING:-0}" == 1 ]] || "$INFRA_DIR/kill_switch.sh" disarm
"$INFRA_DIR/autoscaler/run.sh" stop || echo "WARNING: autoscaler still running; teardown continues" >&2

"$INFRA_DIR/gcp/public_pool.sh" down

echo "== deleting every vc-* VM"
while read -r name zone; do
  [[ -n "$name" ]] || continue
  echo "   $name ($zone)"; gc compute instances delete "$name" --zone="$zone" >/dev/null
done < <(gc compute instances list --filter="name~'^vc-'" --format='value(name,zone.basename())' 2>/dev/null)

for t in $(gc compute instance-templates list --filter="name~'^vc-'" --format='value(name)' 2>/dev/null); do
  echo "== deleting template $t"; gc compute instance-templates delete "$t" >/dev/null
done

if [[ "${1:-}" == --local ]]; then
  echo "== local: docker compose down"; (cd "$INFRA_DIR" && docker compose down)
fi

echo
echo "=== anything billable still in project $PROJECT_ID (empty = nothing):"
echo "--- instances";          gc compute instances list --format='table(name,zone.basename(),status)'
echo "--- managed groups";     gc compute instance-groups managed list --format='table(name,location(),targetSize)'
echo "--- instance templates"; gc compute instance-templates list --format='table(name)'
echo "--- disks";              gc compute disks list --format='table(name,zone.basename(),sizeGb)'
echo "--- static IPs";         gc compute addresses list --format='table(name,region.basename(),status)'
echo "--- snapshots";          gc compute snapshots list --format='table(name)'
echo "--- custom images";      gc compute images list --no-standard-images --format='table(name)'
echo "--- forwarding rules";   gc compute forwarding-rules list --format='table(name)'
