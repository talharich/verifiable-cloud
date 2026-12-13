#!/usr/bin/env bash
# Stops what start_local.sh started (by the pids it saved; Redis is left running). The worker finishes the task
# it is on first (SIGTERM), which for a real prove can take a minute or two.
HERE="$(cd "$(dirname "$0")" && pwd)"; RUN="${AGENT_RUN_DIR:-$HERE/.run}"
[[ -f "$RUN/pids" ]] || { echo "nothing running"; exit 0; }
PIDS=$(cat "$RUN/pids"); kill $PIDS 2>/dev/null
for p in $PIDS; do for i in $(seq 1 300); do kill -0 $p 2>/dev/null || break; sleep 1; done; done
rm -f "$RUN/pids" "$RUN/mode"
echo "stopped"
