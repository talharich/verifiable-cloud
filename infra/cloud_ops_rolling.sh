#!/usr/bin/env bash
# Rubric 3.4a, REAL: rolling update of the public MIG to a new instance template while jobs are queued/running.
#   infra/cloud_ops_rolling.sh OUT_DIR [N_JOBS] [SCENARIO_NAME]
# 1. submits N low agent_safety_check jobs (infra/cloud_jobs.py, scenario ops_rolling) in the background;
# 2. waits until at least 2 public workers are busy;
# 3. creates a new template version (gcp/public_pool.sh up: new vc-public-tpl-<time>, set as the MIG's template);
# 4. rolling update: gcloud ... rolling-action start-update --max-surge=1 --max-unavailable=0 (one new VM at a time;
#    an old VM is replaced only once its replacement exists);
# 5. every 10 s logs each VM's template + state + current action to OUT_DIR/logs/ops_rolling_mig.txt;
# 6. waits for every job: cloud_jobs.py exits 0 only if all are done, VALID and dev_mode false (= no job lost).
set -uo pipefail
source "$(dirname "$0")/lib.sh"; load_env
OUT="${1:?OUT_DIR}"; N="${2:-6}"; SC="${3:-ops_rolling}"; LOG="$OUT/logs/${SC}_mig.txt"; mkdir -p "$OUT/logs"
"$PY" "$INFRA_DIR/cloud_jobs.py" --scenario "$SC" --low "$N" --out-dir "$OUT" > "$OUT/logs/${SC}_run.out" 2>&1 &
JP=$!
echo "$(date +%T) submitted $N low jobs (runner pid $JP); waiting for 2 busy public workers" | tee "$LOG"
t0=$SECONDS
until (( $(curl -s "$CONTROL_API/workers" | jq '[.[] | select(.pool=="public" and .state=="busy")] | length') >= 2 )); do
  printf '\r  [%3ds] busy public workers: %s ' $((SECONDS - t0)) "$(curl -s "$CONTROL_API/workers" | jq '[.[] | select(.pool=="public" and .state=="busy")] | length')"
  ((SECONDS - t0 > 600)) && { echo "no busy workers after 600 s" | tee -a "$LOG"; break; }
  sleep 5
done; echo
OLD=$(gc compute instance-groups managed describe vc-public --zone="$ZONE" --format='value(instanceTemplate.basename())')
echo "$(date +%T) old template $OLD; VMs:" | tee -a "$LOG"
gc compute instance-groups managed list-instances vc-public --zone="$ZONE" --format='table(name.basename(),instanceStatus,version.instanceTemplate.basename(),currentAction)' | tee -a "$LOG"
ASSUME_YES=1 "$INFRA_DIR/gcp/public_pool.sh" up > "$OUT/logs/${SC}_template.txt" 2>&1
NEW=$(gc compute instance-groups managed describe vc-public --zone="$ZONE" --format='value(instanceTemplate.basename())')
echo "$(date +%T) new template version $NEW; starting rolling update (max-surge 1, max-unavailable 0)" | tee -a "$LOG"
gc compute instance-groups managed rolling-action start-update vc-public --zone="$ZONE" \
  --version=template="$NEW" --max-surge=1 --max-unavailable=0 --format='value(name)' 2>&1 | tee -a "$LOG"
while kill -0 "$JP" 2>/dev/null; do
  { echo "--- $(date +%T)"
    gc compute instance-groups managed list-instances vc-public --zone="$ZONE" \
      --format='table[no-heading](name.basename(),instanceStatus,version.instanceTemplate.basename(),currentAction)'
  } >> "$LOG" 2>&1
  printf '\r  [%4ds] %s | VMs on new template: %s   ' $((SECONDS - t0)) "$(tr '\r' '\n' < "$OUT/logs/${SC}_run.out" | grep -o 'jobs finished [0-9/]*' | tail -1)" \
    "$(gc compute instance-groups managed list-instances vc-public --zone="$ZONE" --format='value(version.instanceTemplate.basename())' | grep -c "$NEW")"
  sleep 10
done; echo
wait "$JP"; rc=$?
echo "$(date +%T) jobs runner exit $rc (0 = every job done, VALID, dev_mode false)" | tee -a "$LOG"
echo "$OLD $NEW" > "$OUT/logs/${SC}_templates.txt"
exit $rc
