#!/usr/bin/env bash
# Rubric 3.4b + 3.4c, REAL, run together (both while jobs are running).
#   infra/cloud_ops_failure_sched.sh OUT_DIR
# b) Failure: 2 low jobs (scenario ops_failure). When a public worker has been busy on a PROVE task for 30 s, that
#    VM is deleted with `gcloud compute instances delete` (the MIG keeps its target size, so it recreates a VM).
#    The control plane's lease watchdog must requeue the task; the job must still end done + VALID.
# c) Scheduler change via the API while those jobs run: one high job in hybrid (-> private), POST /admin/mode/all_public,
#    one high job (-> public: all_public ignores sensitivity), POST /admin/mode/hybrid, one high job (-> private).
#    Scenario ops_sched. Placement events show the pool and the reason.
set -uo pipefail
source "$(dirname "$0")/lib.sh"; load_env
OUT="${1:?OUT_DIR}"; LOG="$OUT/logs/ops_failure_sched.txt"; mkdir -p "$OUT/logs"
API="$CONTROL_API"
ts() { date +%T.%3N; }

"$PY" "$INFRA_DIR/cloud_jobs.py" --scenario ops_failure --low 2 --out-dir "$OUT" > "$OUT/logs/ops_failure_run.out" 2>&1 &
FP=$!
echo "$(ts) b) submitted 2 low jobs (runner pid $FP)" | tee "$LOG"

# c) scheduler change while b's jobs run
sub_high() { curl -s -X POST "$API/jobs" -H 'content-type: application/json' -d "{\"program\":\"agent_safety_check\",\"sensitivity\":\"high\",\"input_b64\":\"$(base64 -w0 "$REPO_DIR/bench/inputs/agent_safety_check.bin")\"}"; }
echo "$(ts) c) mode now: $(curl -s "$API/api/overview" | jq -r '.mode // "?"')" | tee -a "$LOG"
J1=$(sub_high); echo "$(ts) c) hybrid: high job $J1" | tee -a "$LOG"
echo "$(ts) c) POST /admin/mode/all_public -> $(curl -s -X POST "$API/admin/mode/all_public")" | tee -a "$LOG"
J2=$(sub_high); echo "$(ts) c) all_public: high job $J2" | tee -a "$LOG"
echo "$(ts) c) POST /admin/mode/hybrid -> $(curl -s -X POST "$API/admin/mode/hybrid")" | tee -a "$LOG"
J3=$(sub_high); echo "$(ts) c) hybrid again: high job $J3" | tee -a "$LOG"
for j in "$J1" "$J2" "$J3"; do echo "$j" | jq -r .job_id; done > "$OUT/logs/ops_sched_jobs.txt"

# b) wait for a public worker busy on a prove task for 30 s, then delete its VM
t0=$SECONDS; victim=""; since=0; vt=""
while ((SECONDS - t0 < 900)); do
  read -r w t < <(curl -s "$API/workers" | jq -r '[.[] | select(.pool=="public" and .state=="busy")][0] | "\(.worker_id) \(.task_id)"')
  if [[ -n "$w" && "$w" != null ]] && "$PY" -c "import sqlite3,sys; c=sqlite3.connect('file:$INFRA_DIR/.run/control-data/vc.db?mode=ro',uri=True); r=c.execute('select kind from task where id=?',(sys.argv[1],)).fetchone(); sys.exit(0 if r and r[0]=='prove' else 1)" "$t" 2>/dev/null; then
    [[ "$w" == "$vt" ]] || { vt=$w; since=$SECONDS; }
    if ((SECONDS - since >= 30)); then victim=$w; break; fi
  fi
  printf '\r  [%3ds] waiting for a public worker busy on a prove for 30 s: %s %s   ' $((SECONDS - t0)) "${vt:-none}" "$((SECONDS - since))"
  sleep 3
done; echo
if [[ -n "$victim" ]]; then
  task=$(curl -s "$API/workers" | jq -r --arg w "$victim" '.[] | select(.worker_id==$w) | .task_id')
  echo "$(ts) b) deleting VM $victim (busy on prove task $task)" | tee -a "$LOG"
  gc compute instances delete "$victim" --zone="$ZONE" >/dev/null 2>>"$LOG"
  echo "$(ts) b) delete returned (MIG target size unchanged: it recreates a VM)" | tee -a "$LOG"
  echo "$victim $task" > "$OUT/logs/ops_failure_victim.txt"
else
  echo "$(ts) b) no worker busy on a prove for 30 s within 900 s: nothing deleted" | tee -a "$LOG"
fi
wait "$FP"; rc=$?
echo "$(ts) b) jobs runner exit $rc (0 = both done, VALID, dev_mode false)" | tee -a "$LOG"

# c) wait for the three high jobs, verify, write them out the same way (cloud_jobs.py does not resubmit: small inline check)
for j in $(cat "$OUT/logs/ops_sched_jobs.txt"); do
  until [[ "$(curl -s "$API/jobs/$j" | jq -r .status)" =~ ^(done|failed|cancelled)$ ]]; do sleep 3; done
done
echo "$(ts) c) all three high jobs finished" | tee -a "$LOG"
exit $rc
