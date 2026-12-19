# First real cloud session: 2026-12-19, GCP project verifiable-cloud, asia-south1-a (rubric 3.3 / 3.4 / 3.5)

**REAL proofs only.** Worker image `ghcr.io/abdurrafay2006/vc-worker:d6dbc79b2fb0` (RISC Zero 3.1.0).
Every job row has `dev_mode` 0 on every task, and every receipt was checked with the image's
`vc-verify` + `guests/programs.json` (VALID). Program: agent_safety_check (1 segment), input
`bench/inputs/agent_safety_check.bin`.

Setup: control plane, Redis, MinIO and 1 private vc-worker on Talha's laptop (Docker Desktop, WSL2).
Public pool = MIG `vc-public`, e2-standard-4 **Spot**, workers reach the laptop over Tailscale
(100.x), autoscaler `infra/autoscaler` ON (min 0, max 3, 60 s cooldown). The confidential pool
(c2d + SEV) was **not deployed** (skipped for time; `CONF_MAX_WORKERS=0`). Teardown complete at
22:25:49; see `teardown_proof.txt`.

First job (before anything else): `j_6dd2c6d9`, low -> public, VM vc-public-ksjf, prove 211.2 s,
227.4 s submit to receipt, **VALID** (`first_job_*`).

## Rubric 3.3: autoscaler ON, Low / Normal / Peak

Each scenario = N low jobs (-> public) + 1 high job (-> laptop private pool, to show placement).
Every scenario started with the MIG at 0 VMs. It went back to 0 by itself after Low (21:18:02) and Normal
(21:28:48). After Peak it was still in its 60 s cooldown when the rolling-update test (3.4a) sent new jobs
(21:49:53), so it stayed at 3. At the end of the session the autoscaler had scaled 3 -> 1, and teardown
deleted the MIG (`autoscaler_decisions.txt`).

| | Low | Normal | Peak |
|---|---|---|---|
| Users / jobs submitted | 3 (2 low -> public, 1 high -> private) | 7 (6 low -> public, 1 high -> private) | 16 (15 low -> public, 1 high -> private) |
| Jobs processed | 3/3 done, all VALID: True, dev_mode false: True | 7/7 done, all VALID: True, dev_mode false: True | 16/16 done, all VALID: True, dev_mode false: True |
| CPU | public VMs avg 34.3 %, peak 100.2 % (Cloud Monitoring, 4 VMs) | public VMs avg 40.4 %, peak 98.9 % (Cloud Monitoring, 6 VMs) | public VMs avg 50.1 %, peak 100.1 % (Cloud Monitoring, 6 VMs) |
| Memory | peak 4.31 GiB per VM (of 16 GiB) | peak 4.26 GiB per VM (of 16 GiB) | peak 4.23 GiB per VM (of 16 GiB) |
| VMs / containers | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> back to 0 at 21:18:03; workers alive peak 3; private: 1 laptop container; public queue peak 2 | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> back to 0 at 21:28:49; workers alive peak 3; private: 1 laptop container; public queue peak 6 | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> not back to 0: next test's jobs arrived at 21:49:53; workers alive peak 3; private: 1 laptop container; public queue peak 15 |
| Completion time | low jobs min 365.5 s, avg 366.2 s, max 366.9 s; all jobs 367.0 s | low jobs min 555.5 s, avg 560.2 s, max 565.5 s; all jobs 565.5 s | low jobs min 979.8 s, avg 1091.8 s, max 1240.7 s; all jobs 1241.0 s |
| Throughput | 0.49 jobs/min | 0.74 jobs/min | 0.77 jobs/min |
| Cost (USD) | $0.0243 = public 724 VM-s x $0.102/h + private 84 s x $0.161/h | $0.0492 = public 1608 VM-s x $0.102/h + private 81 s x $0.161/h | $0.1062 = public 3632 VM-s x $0.102/h + private 74 s x $0.161/h |

What each row means:
- **Users / jobs submitted**: jobs sent to the control API at once by `infra/cloud_jobs.py`, one per simulated user.
- **Jobs processed**: jobs that reached `done`, and whether every receipt verified and every task had dev_mode 0.
- **CPU**: Cloud Monitoring `compute.googleapis.com/instance/cpu/utilization`, one sample per VM per minute.
  "avg" is the mean over the public VMs alive in the scenario window, boot and idle minutes included;
  "peak" is the highest one-minute value of any VM.
- **Memory**: Cloud Monitoring `instance/memory/balloon/ram_used`, highest value of any VM (each VM has 16 GiB).
- **VMs / containers**: MIG target size at submit, its highest value and whether it came back to 0 (`timeline.csv`
  public_vms_target), highest number of public
  workers sending heartbeats, the private container count, and the longest public queue seen.
- **Completion time**: submit to receipt per low job (min / avg / max), then first submit to last job done.
- **Throughput**: jobs done / (first submit to last done), in jobs per minute.
- **Cost**: public VM-seconds in the scenario window (VMs RUNNING x seconds, from `timeline.csv`) x 0.102 $/h,
  plus the private job seconds x 0.161 $/h (rates: `control/config.yaml`; see `economics.md`).

Reading: one e2-standard-4 proves one job in about 212 s, so 3 VMs give about 0.8 jobs/min at best.
Peak (15 jobs) reached 0.77 jobs/min with the pool pinned at the max of 3 VMs and a queue of up to 15.
More VMs would scale that up linearly; the limit of 3 was the agreed spend. In Low, throughput is lower
because 2 jobs cannot fill 3 VMs and the VM boot (about 1 min 45 s) is part of each job's time.

## Files

| File | What is in it |
|---|---|
| `<scenario>_jobs.csv` | one row per job. **scenario** = run name; **mode** = real; **job_id**; **sensitivity** low/high; **pool** where the scheduler placed it; **status** done/failed; **dev_mode** of the job (0 = real proof); **task_dev_modes** = dev_mode of each task; **segments**; **workers** = every worker that held one of its tasks; **prove_worker** = the worker whose prove succeeded; **prove_s** = seconds of that prove; **attempts_max** = highest attempt of any task (1 = no requeue); **created_at / finished_at** (epoch s); **queue_wait_s** = submit to first task start; **job_s** = submit to receipt; **verify** VALID / INVALID / NO RECEIPT; **verify_detail** = vc-verify's message |
| `<scenario>_summary.json` | totals for the scenario: jobs in/done, all_valid, all_dev_mode_false, placement per sensitivity, low job min/avg/max s, total s, throughput, public VMs used, time window (epoch) |
| `<scenario>_timeline.csv` | queue length and workers over time for that scenario (2 s rows, from 30 s before the first submit to 150 s after the last job): **t_since_submit_s**; **public_queue** = public tasks waiting in Redis; **public_vms_target** = the MIG's target size; **public_vms_running** = VMs RUNNING in GCP; **public_workers_ready** = public workers with a live heartbeat; **autoscaler_last_decision** |
| `timeline.csv` | the same for the whole session (one row per 2 s, 21:00 to 22:24), plus the confidential columns (unused) and total vCPUs |
| `autoscaler_decisions.txt` | every autoscaler decision (scale / hold / error) with time, pool, reason and queue, old -> new size |
| `<scenario>_vm_metrics.csv` | Cloud Monitoring per VM per minute: **vm**, **time_utc**, **cpu_pct** (0-100 % of 4 vCPUs), **mem_used_gib** |
| `<scenario>_vm_metrics_summary.csv` | per VM: **samples** (minutes), **cpu_avg_pct**, **cpu_peak_pct**, **mem_peak_gib** |
| `rubric_3_3.csv / .md` | the table above (built by `infra/cloud_rubric.py`, nothing typed in by hand) |
| `ops_scenarios.md`, `ops_*` | rubric 3.4: rolling update, VM failure, scheduler change (real) |
| `economics.md`, `cost_*.csv`, `cost_summary.json`, `economics_scenarios.csv` | rubric 3.5 cost (`infra/cloud_cost.py`) |
| `receipts/` | every receipt fetched for verification |
| `logs/<scenario>_events.txt` | control-plane events of each job: epoch, local time, kind (placement / task / lease / job), message |
| `logs/timeline_before_redis_fix.csv` | **wrong queue/worker columns**: recorded while laptop scripts read a native WSL Redis (INTEGRATION_ISSUES #21); kept only for the record |
| `teardown_proof.txt` | gcloud lists after teardown: 0 instances, groups, templates, disks, addresses |

Scripts (all in `infra/`): `cloud_jobs.py` (submit + poll + verify), `cloud_metrics.py` (Cloud
Monitoring), `cloud_rubric.py` (the table), `cloud_ops_rolling.sh` (3.4a), `cloud_ops_failure_sched.sh`
(3.4b + c), `cloud_cost.py` (3.5).

## GCP console screenshots (all times 2026-12-19, PKT = UTC+5)

The MIG and its VMs were deleted at 22:23 to 22:25, so the MIG page no longer exists. These views keep history:

1. **CPU per VM (Metrics Explorer)**: https://console.cloud.google.com/monitoring/metrics-explorer?project=verifiable-cloud
   Metric: *VM Instance > Instance > CPU utilization*; filter `instance_name` starts with `vc-public`; group by instance_name.
   Windows: whole session 21:00 to 22:30; Low 21:10 to 21:18; Normal 21:18 to 21:28; Peak 21:28 to 21:50;
   rolling update 21:49 to 22:03 and 22:14 to 22:24; VM failure 22:03 to 22:15.
2. **Memory per VM**: same page, metric *VM Instance > Memory > VM memory used* (balloon/ram_used), same filter and windows.
3. **MIG size over time**: same page, metric *Instance Group > Instance group size* (instance_group `vc-public`),
   21:00 to 22:30. It shows 0 -> 3 -> 0 for each scenario.
4. **VM create/delete log (autoscaler, rolling update, deleted VM)**, Logs Explorer with the query and window already set:
   https://console.cloud.google.com/logs/query;query=resource.type%3D%22gce_instance%22%0AprotoPayload.methodName%3A%28%22compute.instances.insert%22%20OR%20%22compute.instances.delete%22%29%0Aoperation.last%3Dtrue%0AprotoPayload.resourceName%3A%22vc-public%22;startTime=2026-12-19T15:55:00Z;endTime=2026-12-19T17:30:00Z?project=verifiable-cloud
   For 3.4b, look at 22:07:39 (delete of vc-public-4tnh) and its re-create right after.
5. **Teardown proof**: https://console.cloud.google.com/compute/instances?project=verifiable-cloud and
   https://console.cloud.google.com/compute/instanceGroups/list?project=verifiable-cloud (both empty).
6. **Cost (from about 24 h later)**: https://console.cloud.google.com/billing/reports, filtered to project
   verifiable-cloud, 2026-12-19, grouped by SKU. Needs a billing-account viewer; this gcloud account had none.
