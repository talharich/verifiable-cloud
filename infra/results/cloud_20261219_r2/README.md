# Cloud round 2: 2026-12-20 00:12 to 00:54 PKT, GCP verifiable-cloud, asia-south1-a

**REAL proofs only.** Worker image `ghcr.io/abdurrafay2006/vc-worker:d6dbc79b2fb0` (RISC Zero 3.1.0). Every
task has `dev_mode` 0, and every receipt was checked with the image's `vc-verify` + `guests/programs.json`
(VALID). Control plane, Redis, MinIO and 1 private worker run on the laptop; cloud workers reach them
over Tailscale. **The autoscaler was OFF** in this round: the public MIG size was set by hand (1, then 3)
so that each run had a fixed number of workers.

## Step 0: preflight (quota, asia-south1)

| Quota | Limit | Used | Result |
|---|---|---|---|
| CPUS (regional) | 100 | 0 | OK |
| E2_CPUS | 0 | 0 | the regional CPUS limit applies instead (e2 VMs worked, as in round 1) |
| C2D_CPUS | 100 | 0 | OK: confidential VM created |
| N2D_CPUS | **0** | 0 | **n2d-standard-4 comparison skipped** (no quota increase requested) |
| CPUS_ALL_REGIONS | 32 | 0 | peak use this round: 16 vCPUs (3 e2 + 1 c2d) |

## Step 1: confidential pool (c2d-standard-4, AMD SEV)

`infra/gcp/confidential_pool.sh up` created `vc-conf-1`: SEV, no service account, maximum run time 3 h,
pool=confidential with its own Redis ACL user and MinIO user (the `*_CONFIDENTIAL` credentials in infra/.env,
passed as VM metadata). Its worker sent its first heartbeat at about 00:15:00, roughly 2 min after the create.

**SEV evidence:**
- `conf_vm_describe.json` (gcloud describe): `"confidentialInstanceConfig": {"confidentialInstanceType": "SEV"}`,
  `cpuPlatform: AMD Milan`, `machineType: c2d-standard-4`, `onHostMaintenance: TERMINATE`, no service accounts.
- `conf_vm_sev_dmesg.txt` (the VM's own kernel log, read from the serial console, no SSH needed):
  `Memory Encryption Features active: AMD SEV`, `SEV: Status: SEV`, `Memory encryption is active and system is using DMA bounce buffers`.

| Job | Program | Submitted | Pool | Worker | Prove (s) | Submit to receipt (s) | Receipt |
|---|---|---|---|---|---|---|---|
| `j_31081f78` | hash_loop (524,288 cycles, 1 chunk) | **19 Dec 20:35** (waited, no confidential worker existed) | confidential | vc-conf-1 | 246.9 | 13,449.7 (3 h 44 min: almost all of it waiting in the queue) | VALID, dev_mode 0 |
| `j_c4d69b32` | agent_safety_check | 00:15:33 | confidential | vc-conf-1 | 145.6 | 521.9 | VALID, approve=true, dev_mode 0 |
| `j_9429211c` | agent_safety_check | 00:15:33 | confidential | vc-conf-1 | 145.9 | 528.2 | VALID, approve=true, dev_mode 0 |

All 3 medium jobs were placed on confidential (`medium default: confidential VM (encrypted memory)`), and none
ran on public or private (`conf_jobs.csv`: every task's worker is vc-conf-1). The 2 new jobs waited
for `j_31081f78`: there is one worker, and the pool's queue is first in, first out.
Files: `conf_jobs.csv`, `conf_tasks.csv`, `logs/conf_events.txt`, `conf_vm_metrics*.csv` (CPU only:
GCP reports no memory metric for this SEV VM, since SEV VMs have no memory balloon device).

## Step 2: distributed proving speedup (the main result)

One hash_loop job, **300 loops = 3 chunks at po2 19** (100 loops = 1 chunk; `bench/make_inputs.py`), same input file
(`hash_loop_300.bin` = u32 300) both times, public pool (e2-standard-4 Spot), autoscaler off.
**Why 3 chunks and not 6:** a chunk takes about 380 s on e2. With 6 chunks, 1 worker would need about 6 x 380 + 5 joins x 61 s, roughly
43 min, which is over the 30 min limit. 3 chunks also splits evenly over 3 workers. Memory: each VM peaked at 6.2 to 6.3 GiB of 16 GB.

| | split_1worker | split_3worker |
|---|---|---|
| job_id | j_e9531eee | j_c045b7db |
| workers_in_pool | 1 | 3 |
| workers_that_proved | 1 | 3 |
| chunks | 3 | 3 |
| segments | 3 | 3 |
| execute_s | 4.3 | 4.4 |
| prove_s_per_chunk | 376.1 381.9 379.3 | 382.1 392.6 379.8 |
| prove_s_sum | 1137.3 | 1154.5 |
| prove_phase_wall_s | 1140.7 | 392.6 |
| joins | 2 | 2 |
| join_s_each | 61.0 60.9 | 61.2 61.4 |
| join_s_sum | 121.9 | 122.6 |
| finalize_s | 4.6 | 4.6 |
| submit_to_receipt_s | 1279.2 | 528.5 |
| verify | VALID | VALID |
| dev_mode | 0 | 0 |
| requeued_or_lost_tasks | 0 | 0 |
| speedup_vs_1worker | 1.0 | 2.42 |
| efficiency | 1.0 | 0.81 |

Columns: **workers_in_pool** = MIG size during the run; **workers_that_proved** = how many different VMs proved a chunk;
**prove_s_per_chunk** = run time of each chunk's prove task (chunk 0, 1, 2); **prove_s_sum** = all prove work added up;
**prove_phase_wall_s** = clock time from the first chunk prove starting to the last one ending; **joins** = merge steps that
combine two chunk proofs into one; **submit_to_receipt_s** = clock time from submit to the final receipt;
**speedup** = time with 1 worker / this time; **efficiency** = speedup / workers.

Who proved what, 3-worker run (`split_3worker_tasks.csv`): chunk 0 on vc-public-jkx0 (382.1 s), chunk 1 on vc-public-h92r
(392.6 s), chunk 2 on vc-public-t0rt (379.8 s), all starting at 00:38:58. Then join 0-1 ran on t0rt (61.2 s) and join 0-2 on jkx0
(61.4 s). In the 1-worker run, t0rt did all 7 tasks one after another (`split_1worker_tasks.csv`).

**Result: 1279.2 s with 1 worker against 528.5 s with 3 workers, so speedup 2.42x and efficiency 0.81.** Both receipts are VALID.

**Why it is not exactly 3x:**
1. **Some work cannot be shared out.** Only the 3 chunk proofs run in parallel. Execute (4 s), the 2 joins (61 s each)
   and finalize (5 s) are about 142 s that take just as long with 3 workers. The joins also have to run one after the
   other, because join 0-2 needs the result of join 0-1.
2. **The slowest chunk sets the pace.** The parallel phase ends when the last chunk does: 392.6 s (chunk 1), not the
   average of 385 s.
3. **Handover gaps:** each task starts 1 to 2 s after the previous one ends (workers poll the queue).

Check: (1137.3 s of proving / 3) + 142 s of fixed work = 521 s ideal, against 528.5 s measured. That fits.
With more chunks per worker, the fixed part matters less: a 30-chunk job on 3 workers would come much closer to 3x.

## Step 3: same proof (agent_safety_check, 1 chunk) on different machines

| Machine | Prove (s) | Source | Rate (USD/h) | USD per proof |
|---|---|---|---|---|
| e2-standard-4 Spot (public) | 211.6 avg (208.0 to 226.8, 32 proofs) | round 1, `../cloud_20261219/cost_per_proof.csv` | 0.102 | 0.00600 |
| **c2d-standard-4 AMD SEV (confidential)** | **145.75 avg (145.6, 145.9; 2 proofs)** | this round, `conf_jobs.csv` | 0.150 | **0.00607** |
| laptop container (private) | 79.5 avg (3 proofs) | round 1 | (0.161 assumed) | (0.00355) |
| n2d-standard-4 | not run | N2D_CPUS quota is 0 in asia-south1 | | |

Rates come from `control/config.yaml` `rates_usd_per_hour` (Google Cloud Billing Catalog, asia-south1, prices effective
2026-12-11). public 0.102 = e2-standard-4 Spot 0.0966 + Spot IP 0.0025 + 20 GB disk 0.0033. confidential 0.150 = c2d-standard-4
on-demand 0.1199 + AMD SEV vCPU charge 0.0219 + IP 0.005 + disk 0.0033 (the SEV per-GB charge is not in the catalog, so it is
left out). **Reading:** the SEV c2d proves 1.45x faster than the e2 Spot, and the cost per proof comes out about the same
(+1 %). Encrypted memory adds essentially nothing to the price of a proof.

## Cost of this round

VM lifetimes come from the Cloud Audit Logs (create to delete, `cost_vms.csv`), at the rates above:

| VM | Pool | Alive (s) | USD |
|---|---|---|---|
| vc-conf-1 (c2d SEV) | confidential | 2,447.5 | 0.1020 |
| vc-public-t0rt | public | 2,111.7 | 0.0598 |
| vc-public-h92r | public | 705.3 | 0.0200 |
| vc-public-jkx0 | public | 703.5 | 0.0199 |
| **Total** | | **5,968** | **0.2017** |

These are upper bounds: GCP bills from RUNNING (about 20 s after the create) to STOPPED. Proof work only, for the split job:
1 worker = 1 x 1279.2 s = 1279 VM-s = $0.0362; 3 workers = 3 x 528.5 s = 1586 VM-s = $0.0449. **3 workers cost 24 % more
VM-time for a result 2.42x sooner.** That extra is 1 / efficiency: the 3 workers sit partly idle while the joins run.
(`cost_summary.json`, `cost_per_proof.csv`, `cost_vms.csv`.)

## GCP console screenshots (all times PKT = UTC+5, 2026-12-20)

1. **Confidential VM details page**, available 00:13 to 00:53 only (deleted at teardown; screenshot missed if not taken then):
   https://console.cloud.google.com/compute/instancesDetail/zones/asia-south1-a/instances/vc-conf-1?project=verifiable-cloud
   It shows Confidential VM service: AMD SEV, machine type c2d-standard-4, and CPU platform AMD Milan.
2. **CPU per VM**, Metrics Explorer: https://console.cloud.google.com/monitoring/metrics-explorer?project=verifiable-cloud
   Metric *VM Instance > Instance > CPU utilization*, filter instance_name starts with `vc-`, group by instance_name.
   Windows: **00:12 to 00:50** (whole round); 1-worker run **00:15:30 to 00:37:00** (only vc-public-t0rt, near 100 %);
   3-worker run **00:38:50 to 00:47:45** (3 VMs at 100 % together for about 6.5 min); confidential jobs **00:15:00 to 00:24:30** (vc-conf-1).
3. **Group size**: same page, metric *Instance Group > Instance group size*, group `vc-public`, **00:12 to 00:50**: 1 from
   00:13:46, 3 from 00:37:08, gone at 00:48:08 (`timeline.csv`).
4. **VM create/delete log** (Logs Explorer, query and window already set):
   https://console.cloud.google.com/logs/query;query=resource.type%3D%22gce_instance%22%0AprotoPayload.methodName%3A%28%22compute.instances.insert%22%20OR%20%22compute.instances.delete%22%29%0Aoperation.last%3Dtrue%0AprotoPayload.resourceName%3A%22vc-%22;startTime=2026-12-19T19:10:00Z;endTime=2026-12-19T20:20:00Z?project=verifiable-cloud
5. **Teardown proof**: https://console.cloud.google.com/compute/instances?project=verifiable-cloud and
   https://console.cloud.google.com/compute/instanceGroups/list?project=verifiable-cloud (both empty).

## Files

`conf_*` step 1; `split_*` step 2 (`*_tasks.csv`: one row per task: **kind**, **chunks** (lo-hi), **worker**, **attempt**,
**status**, **dev_mode**, **start_local / end_local**, **run_s**, **s_after_submit_start / _end**); `*_jobs.csv` (same columns as round 1, plus
**program** and **cycles**); `*_vm_metrics*.csv` (Cloud Monitoring); `timeline.csv` (every 2 s: queues, MIG target/running,
workers ready; written by the recorder, whose header text is for stub tests: see line 1); `cost_*`; `teardown_proof.txt`;
`receipts/`; `logs/`.
Scripts: `infra/cloud_jobs.py` (now takes --medium, --program, --input, --attach and writes per-task rows), `infra/cloud_split.py` (speedup table),
`infra/cloud_cost.py` (prices confidential VMs at the confidential rate), `infra/cloud_metrics.py`.
