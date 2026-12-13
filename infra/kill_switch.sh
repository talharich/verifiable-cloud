#!/usr/bin/env bash
# Kill switch for live cloud tests: if the run is still going after MINUTES, tear it all down on its own.
#   infra/kill_switch.sh arm MINUTES   start it detached (pid infra/.run/kill_switch.pid, log infra/.run/kill_switch.log)
#   infra/kill_switch.sh disarm        cancel it (normal end of a run)
#   infra/kill_switch.sh status        armed or not, minutes left
# When it fires: stop the recorder (infra/.run/record_live.pid), run infra/teardown.sh (stops the
# autoscaler via infra/autoscaler/run.sh, deletes MIG, templates and every vc-* VM, lists what is
# left; retried up to 3 times while VMs remain), then restore infra/.env (infra/env_swap.sh restore).
set -uo pipefail
INFRA_DIR="$(cd "$(dirname "$0")" && pwd)"
RUN="$INFRA_DIR/.run"; PIDF="$RUN/kill_switch.pid"; DL="$RUN/kill_switch.deadline"; LOG="$RUN/kill_switch.log"
source "$INFRA_DIR/lib.sh"   # gcloud_login_check: arming is pointless if the teardown couldn't log in
ts() { date '+%H:%M:%S'; }
is_ks() {  # is_ks PID: a live bash running this script's _wait loop
  local a=()
  [[ -r "/proc/$1/cmdline" ]] || return 1
  mapfile -d '' a <"/proc/$1/cmdline" 2>/dev/null || return 1
  [[ "${a[*]}" == *kill_switch.sh*_wait* ]]
}
alive() { [[ -f "$PIDF" ]] && is_ks "$(cat "$PIDF")"; }

fire() {
  echo "$(ts) KILL SWITCH FIRED: tearing everything down"
  export VC_KILL_SWITCH_FIRING=1   # teardown.sh must not disarm (kill) us mid-teardown
  trap '' TERM
  if [[ -f "$RUN/record_live.pid" ]]; then kill "$(cat "$RUN/record_live.pid")" 2>/dev/null && echo "$(ts) recorder stopped"; fi
  local i left
  for i in 1 2 3; do
    "$INFRA_DIR/teardown.sh"
    left="$(gcloud compute instances list --filter="name~'^vc-'" --format='value(name)' --quiet 2>/dev/null | wc -l)"
    echo "$(ts) teardown pass $i: $left vc-* VM(s) left"
    ((left == 0)) && break
    sleep 60
  done
  "$INFRA_DIR/env_swap.sh" restore
  echo "$(ts) kill switch done"
}

case "${1:-}" in
  arm)
    m="${2:?usage: kill_switch.sh arm MINUTES}"; [[ "$m" =~ ^[0-9]+$ ]] || { echo "MINUTES must be a number" >&2; exit 2; }
    alive && { echo "already armed (pid $(cat "$PIDF"))"; exit 1; }
    gcloud_login_check || exit 1
    mkdir -p "$RUN"; echo $(( $(date +%s) + m * 60 )) >"$DL"
    rm -f "$PIDF"
    setsid nohup "$0" _wait >>"$LOG" 2>&1 < /dev/null &
    for _ in $(seq 1 50); do alive && break; sleep 0.1; done     # the loop writes its own pid ($$)
    alive || { echo "kill switch failed to start; see infra/.run/kill_switch.log" >&2; exit 1; }
    echo "kill switch armed: fires at $(date -d "@$(cat "$DL")" '+%H:%M:%S') ($m min) unless disarmed; pid $(cat "$PIDF"), log infra/.run/kill_switch.log" ;;
  _wait)
    echo $$ >"$PIDF"
    sp=""
    trap 'kill $sp 2>/dev/null; echo "$(ts) disarmed"; rm -f "$PIDF"; exit 0' TERM INT
    echo "$(ts) armed (pid $$), fires at $(date -d "@$(cat "$DL")" '+%H:%M:%S')"
    while (( $(date +%s) < $(cat "$DL") )); do
      sleep 15 & sp=$!; wait "$sp"
      (( ($(cat "$DL") - $(date +%s)) % 300 < 15 )) && echo "$(ts) $(( ($(cat "$DL") - $(date +%s)) / 60 )) min left"
    done
    fire
    rm -f "$PIDF" ;;
  disarm)
    if alive; then
      p="$(cat "$PIDF")"; kill "$p"
      for _ in $(seq 1 50); do is_ks "$p" || break; sleep 0.1; done
      if is_ks "$p"; then echo "kill switch pid $p did not stop" >&2; exit 1; fi
      echo "kill switch disarmed (pid $p)"
    else echo "kill switch was not armed"; fi
    rm -f "$PIDF" ;;
  status)
    if alive; then echo "armed (pid $(cat "$PIDF")): $(( ($(cat "$DL") - $(date +%s)) / 60 )) min left"; else echo "not armed"; fi ;;
  *) echo "usage: $0 arm MINUTES | disarm | status" >&2; exit 2 ;;
esac
