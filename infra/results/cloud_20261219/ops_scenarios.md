# Rubric 3.4: operations scenarios, REAL (2026-12-19, GCP verifiable-cloud, asia-south1-a)

All jobs are agent_safety_check (1 segment), proved by the real vc-worker image
`ghcr.io/abdurrafay2006/vc-worker:d6dbc79b2fb0`. Every job row below was checked for `dev_mode` = 0 on
every task, and every receipt was checked with the image's `vc-verify` + `guests/programs.json`.
Times are laptop local time (UTC+5). Control-plane event timestamps come from the control API's `events`
table (`logs/ops_*_events.txt`: epoch, local time, kind, message).

Public pool: MIG `vc-public`, e2-standard-4 Spot, autoscaler ON (min 0, max 3). Private pool: 1 vc-worker
container on the laptop. The confidential pool was not deployed this session (skipped to save time).

## a) Software update: rolling update of vc-public while jobs are queued

Command: `infra/gcp/public_pool.sh up` creates a new instance template version and sets it on the MIG, then
`gcloud compute instance-groups managed rolling-action start-update vc-public --version=template=<new>
--max-surge=1 --max-unavailable=0`. That replaces one VM at a time, and an old VM is deleted only after
its replacement has been created. Run twice. The first run lost jobs, and the second run is the result.

**Run 1 (21:49, 6 low jobs), 3 of 6 jobs FAILED.** Files: `ops_rolling_jobs.csv`,
`logs/ops_rolling_mig.txt`, `logs/ops_rolling_events.txt`.

| Time | What happened |
|---|---|
| 21:51:15 | update starts: `vc-public-tpl-20261219-205955` -> `vc-public-tpl-20261219-215006` |
| 21:51:23 to 21:54:51 | 3 new VMs (6p70, dzh1, 4tnh) created, 3 old VMs (zt4x, mjdn, 1gbx) deleted one at a time. Each old VM was mid-prove: `requeued prove ... (attempt 2): heartbeat of vc-public-zt4x / mjdn / 1gbx expired` at 21:52:24, 21:53:39 and 21:54:49 |
| 21:58:30 to 21:58:50 | the heartbeats of **all three new VMs** expired within 20 s of each other. Attempt 3 was spent, and 3 jobs failed (`failed after 3 attempts`), the last at 22:01:28 on a MinIO write timeout to the laptop |
| 22:02:34 | 3 jobs done + VALID, 3 failed (no receipt) |

Cause: VM 6p70's serial log shows `tailscaled` repeatedly dropping its route to the laptop from
21:58:20 (`derp-3 does not know about peer ..., removing route`). The laptop's own load was normal and
the recorder had no gaps. So the tailnet path from GCP to the laptop broke for every VM at once. The
rolling update did not cause that, but it had already spent one of each job's 3 attempts. **Lesson:**
with `max_attempts: 3`, a planned VM replacement and one network blip are enough to fail a job.

**Run 2 (22:14, 3 low jobs), 3 of 3 done, VALID, dev_mode 0, no job lost.** Files:
`ops_rolling2_jobs.csv`, `logs/ops_rolling2_mig.txt` (VM, status, template and action every 10 s),
`logs/ops_rolling2_events.txt`.

| Time | What happened |
|---|---|
| 22:14:46 | 3 low jobs placed on public (3 VMs on `vc-public-tpl-20261219-215006`) |
| 22:16:19 | `requeued prove t_3fdcbbfe (attempt 2): heartbeat of vc-public-dzh1 expired`. That was before the update began, so it was another heartbeat blip. dzh1 then proved it itself (208.5 s) |
| 22:17:08 | new template `vc-public-tpl-20261219-221601`, rolling update starts |
| 22:17:24 | new VM g4pw RUNNING, old 6p70 DELETING. 22:17:34: `requeued prove t_a77f491b (attempt 2): heartbeat of vc-public-6p70 expired` |
| 22:18:13 to 22:20:23 | new bssn and ns19 created, old 4tnh and dzh1 deleted. 22:18:55: `requeued prove t_a77f491b (attempt 3): heartbeat of vc-public-4tnh expired` |
| 22:19:38 / 22:19:44 | `j_a8e65a76` and `j_a47795bf` done (finalized by the new VMs) |
| 22:23:15 | `j_e1486f92` done: prove on new VM bssn (214.8 s), **on its 3rd and last attempt** |

All 3 VMs ended on the new template, and all 3 jobs came back VALID. Nothing was lost, but one job
finished with no attempt to spare.

Smallest fix (Part 3, not done tonight): drain before replace. A worker whose VM is being replaced
should hand its task back before the delete: a VM shutdown script that stops the worker container
gracefully so the task is requeued at once instead of after the heartbeat expires, together with a
requeue that does not count as an attempt when the cause is a planned replacement.
That last part is a control-plane change, so it is a proposal for Eisha (INTEGRATION_ISSUES #22).

## b) Failure: a public worker VM deleted in the middle of a prove

Files: `ops_failure_jobs.csv`, `logs/ops_failure_events.txt`, `logs/ops_failure_sched.txt`,
`logs/ops_failure_victim.txt`.

2 low jobs (`j_30a1d5aa`, `j_44b53df1`) were submitted at 22:03:50. Once VM `vc-public-4tnh` had been
proving `j_30a1d5aa`'s prove task `t_ae4f1983` for 30 s, the VM was deleted with
`gcloud compute instances delete` (outside the autoscaler, like a crash or a Spot preemption).
The script's first automatic pick (22:04:21) caught 4tnh on a task of a job the rolling run (a) had
already given up on. So I repeated the step by hand on a live 3.4b task, and that is the run reported
here.

| Time | Source | What happened |
|---|---|---|
| 22:03:50 | control plane, placement | `job j_30a1d5aa (low) -> public: low default: Spot pool` |
| 22:04:00 | control plane, task | execute done on vc-public-6p70 in 4.2 s |
| 22:07:09 | script | vc-public-4tnh starts the prove of `t_ae4f1983` (seen busy on it from here) |
| 22:07:39 | script | **VM vc-public-4tnh deleted** while proving `t_ae4f1983` |
| 22:08:27 | control plane, lease | `requeued prove t_ae4f1983 (attempt 2): heartbeat of vc-public-4tnh expired` (48 s after the delete) |
| 22:08:37 | gcloud | delete finished. The MIG still has target size 3, so it recreates a VM under the same name, vc-public-4tnh |
| 22:13:59 | control plane, task | `prove t_ae4f1983 done on vc-public-4tnh in 215.0s` (attempt 2, the new VM) |
| 22:14:16 | control plane, job | `job j_30a1d5aa done: 1 segments`. Receipt **VALID**, dev_mode 0 |

The other job, `j_44b53df1`, ran on 6p70 without a break and is VALID too. 2/2 jobs done, 0 lost.
The cost of the failure was about 48 s of detection plus a VM boot, and one wasted partial prove: the
job took 626.5 s against 618.6 s for its neighbour, which had queued behind it.

## c) Scheduler change via the API while jobs run: hybrid -> all_public -> hybrid

Files: `ops_sched_jobs.csv`, `logs/ops_failure_sched.txt`. This ran while (b)'s 2 public jobs were running.
To make a placement change visible, the probe jobs are **high** sensitivity: in hybrid they must go to
private, and in all_public they go to public.

| Time | Call | Probe job (high) | Placed on | Control-plane reason | Receipt |
|---|---|---|---|---|---|
| 22:03:49 | mode is `hybrid` | `j_0934e4a6` | private | `high never leaves private` | VALID, dev_mode 0 |
| 22:03:49 | `POST /admin/mode/all_public` -> `{"mode":"all_public"}` | `j_3fc470fe` | **public** (vc-public-6p70) | `experiment mode all_public (ignores sensitivity)` | VALID, dev_mode 0 |
| 22:03:50 | `POST /admin/mode/hybrid` -> `{"mode":"hybrid"}` | `j_fbbc360a` | private | `high never leaves private` | VALID, dev_mode 0 |

The mode change took effect on the very next submit, and the jobs already running were not touched.
In `all_public` a high-sensitivity input really did travel to a Spot VM: that is what the experiment
mode is for, and it is also why it must stay an admin-only switch.

## Availability, reliability, security, cost

- **Availability.** (b): losing a worker VM in mid-prove did not stop service. The lease watchdog
  requeued the task 48 s later, the MIG replaced the VM by itself, and both jobs finished. (c): mode
  switches need no restart. (a): the pool stayed at 3 VMs during the update (max-unavailable 0), so jobs kept being taken; each replacement cost one prove restart.
- **Reliability.** Every finished job has a receipt that verifies (VALID, dev_mode 0), so a worker
  that dies can cost time but never yields a wrong answer. The limit is `max_attempts: 3`: each loss
  spends one attempt, so two infrastructure events close together can fail a job (that happened in
  (a)'s first run). (a) run 2 lost nothing, but one job used its last attempt.
- **Security.** Worker VMs have no service account (`--no-service-account`) and reach Redis/MinIO/API
  only over Tailscale with per-pool Redis and MinIO users, so a deleted or replaced VM takes no
  credentials beyond its own pool's. `all_public` sends high-sensitivity input to Spot VMs (shown in c):
  `/admin/mode` must stay off the public tunnel. The tunnel guard (`control/public_guard.py`) only lets
  console routes through, and POST /jobs through the tunnel was refused with 403 in the demo_up check.
- **Cost.** A failure costs the partial prove plus a VM boot (about 1 to 1.5 min of an e2-standard-4
  Spot, about $0.002). A rolling update with max-surge 1 runs one extra VM for each replacement, about
  1 to 2 min each. Neither changes the hourly rate. Ops costs show up as longer job times (b: +8 s
  against its neighbour; a: see above), not as a bigger bill.
