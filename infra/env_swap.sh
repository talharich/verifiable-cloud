#!/usr/bin/env bash
# Point infra/.env at the STUB image for one test run, and put it back afterwards.
#   infra/env_swap.sh stub [SECONDS]   back up infra/.env to infra/.run/env.backup, then set
#                                      WORKER_IMAGE=ghcr.io/abdurrafay2006/vc-stub-worker:latest and
#                                      STUB_TASK_SECONDS=SECONDS (default 60). Refuses if a backup exists.
#   infra/env_swap.sh restore          move the backup back over infra/.env
#   infra/env_swap.sh show             print WORKER_IMAGE and STUB_TASK_SECONDS (never any secret)
# Only those two lines change; nothing secret is printed.
set -euo pipefail
INFRA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV="$INFRA_DIR/.env"; BAK="$INFRA_DIR/.run/env.backup"
STUB_IMAGE=ghcr.io/abdurrafay2006/vc-stub-worker:latest

show() { grep -E '^(WORKER_IMAGE|STUB_TASK_SECONDS)=' "$ENV"; }

case "${1:-}" in
  stub)
    secs="${2:-60}"; [[ "$secs" =~ ^[0-9]+$ ]] || { echo "SECONDS must be a number" >&2; exit 2; }
    [[ ! -e "$BAK" ]] || { echo "backup $BAK already exists: run 'env_swap.sh restore' first" >&2; exit 1; }
    mkdir -p "$INFRA_DIR/.run"; cp -p "$ENV" "$BAK"; chmod 600 "$BAK"
    sed -i -E "s|^WORKER_IMAGE=.*|WORKER_IMAGE=$STUB_IMAGE|" "$ENV"
    if grep -q '^STUB_TASK_SECONDS=' "$ENV"; then
      sed -i -E "s|^STUB_TASK_SECONDS=.*|STUB_TASK_SECONDS=$secs|" "$ENV"
    else
      echo "STUB_TASK_SECONDS=$secs" >>"$ENV"
    fi
    echo "infra/.env backed up to infra/.run/env.backup; now:"; show ;;
  restore)
    [[ -e "$BAK" ]] || { echo "no backup to restore; current:"; show; exit 0; }
    mv "$BAK" "$ENV"
    echo "infra/.env restored; now:"; show ;;
  show) show ;;
  *) echo "usage: $0 stub [SECONDS] | restore | show" >&2; exit 2 ;;
esac
