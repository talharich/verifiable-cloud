#!/usr/bin/env bash
# The ONE way to run the autoscaler in the background: up.sh, live tests and dry-runs all use it,
# and teardown.sh / kill_switch.sh stop it with it.
#   infra/autoscaler/run.sh start [--dry-run] [other autoscaler.py args]   (live: refuses without a valid gcloud login)
#                                 log: $AUTOSCALER_LOG (default infra/.run/autoscaler.log)
#   infra/autoscaler/run.sh stop  SIGTERM, wait up to 30 s (a tick may be inside a gcloud call), then SIGKILL
#   infra/autoscaler/run.sh status
# infra/.run/autoscaler.pid is written by autoscaler.py itself (its own pid), never from $! here, so it is
# always the real process however it was started. stop also finds a stray autoscaler.py with no pid file.
set -uo pipefail
source "$(dirname "$0")/../lib.sh"
PIDF="$INFRA_DIR/.run/autoscaler.pid"
LOG="${AUTOSCALER_LOG:-$INFRA_DIR/.run/autoscaler.log}"

is_autoscaler() {  # is_autoscaler PID: a live python running .../autoscaler/autoscaler.py
  local a=()
  [[ -r "/proc/$1/cmdline" ]] || return 1
  mapfile -d '' a <"/proc/$1/cmdline" 2>/dev/null || return 1
  [[ "${a[0]:-}" == *python* && "${a[1]:-}" == *autoscaler/autoscaler.py ]]
}
pids() {  # every running autoscaler: the pid file's, plus strays found by command line
  local p out=()
  [[ -f "$PIDF" ]] && is_autoscaler "$(cat "$PIDF")" && out+=("$(cat "$PIDF")")
  for p in $(pgrep -f 'autoscaler/autoscaler\.py' 2>/dev/null); do
    is_autoscaler "$p" && [[ " ${out[*]} " != *" $p "* ]] && out+=("$p")
  done
  echo "${out[@]}"
}

case "${1:-}" in
  start)
    shift
    running="$(pids)"
    [[ -z "$running" ]] || { echo "autoscaler already running (pid $running); stop it first" >&2; exit 1; }
    if [[ " $* " != *" --dry-run "* ]]; then gcloud_login_check || exit 1; fi   # live mode calls gcloud
    mkdir -p "$INFRA_DIR/.run"; rm -f "$PIDF"
    nohup "$PY" "$INFRA_DIR/autoscaler/autoscaler.py" "$@" >>"$LOG" 2>&1 </dev/null &
    for _ in $(seq 1 75); do            # wait up to 15 s for the process to write its own pid
      if [[ -f "$PIDF" ]] && is_autoscaler "$(cat "$PIDF")"; then
        echo "autoscaler started: pid $(cat "$PIDF") ($*), log ${LOG#"$REPO_DIR"/}"; exit 0
      fi
      sleep 0.2
    done
    echo "autoscaler did not start; last log lines:" >&2; tail -5 "$LOG" >&2; exit 1 ;;
  stop)
    running="$(pids)"
    [[ -n "$running" ]] || { echo "autoscaler not running"; rm -f "$PIDF"; exit 0; }
    echo "== stopping autoscaler (pid $running)"
    kill $running 2>/dev/null
    for _ in $(seq 1 150); do [[ -z "$(pids)" ]] && break; sleep 0.2; done
    left="$(pids)"
    if [[ -n "$left" ]]; then echo "   still running after 30 s: SIGKILL $left"; kill -9 $left 2>/dev/null; sleep 0.5; fi
    rm -f "$PIDF"
    [[ -z "$(pids)" ]] && echo "   autoscaler stopped" || { echo "   could not stop: $(pids)" >&2; exit 1; } ;;
  status)
    running="$(pids)"
    if [[ -n "$running" ]]; then echo "running (pid $running)"; else echo "not running"; fi ;;
  *) echo "usage: $0 start [--dry-run] [args] | stop | status" >&2; exit 2 ;;
esac
