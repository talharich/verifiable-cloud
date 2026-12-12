#!/usr/bin/env bash
# Firewall rule so Tailscale on pool VMs can take DIRECT connections (UDP 41641) instead of relaying
# through a DERP server. Applies to VMs tagged vc-worker (both pool scripts set --tags=vc-worker).
# Firewall rules cost nothing; teardown.sh leaves it in place.
#   firewall.sh up | status | down
set -euo pipefail
source "$(dirname "$0")/../lib.sh"; load_env
RULE=vc-tailscale-udp
exists() { gc compute firewall-rules describe "$RULE" --format='value(name)' >/dev/null 2>&1; }
case "${1:-}" in
  up)
    if exists; then echo "$RULE already exists"; else
      gc compute firewall-rules create "$RULE" --network=default --direction=INGRESS --action=ALLOW \
        --rules=udp:41641 --source-ranges=0.0.0.0/0 --target-tags=vc-worker \
        --description="Tailscale direct connections to vc-worker pool VMs (infra/gcp/firewall.sh)"
    fi
    "$0" status ;;
  status)
    gc compute firewall-rules list --filter="name=$RULE" \
      --format='table(name,direction,sourceRanges.list(),allowed[].map().firewall_rule().list(),targetTags.list())' ;;
  down) exists && gc compute firewall-rules delete "$RULE" || echo "$RULE not present" ;;
  *) echo "usage: $0 up|status|down" >&2; exit 2 ;;
esac
