# Integration issues: Part 3 (infra, dashboard, bench) against Part 1 and Part 2

Found while wiring part3-infra to `main` at `a2ccf5c` (Eisha's PR #2 merged; Part 1 = PR #1,
nothing newer pushed). Part 3 did not edit control/, worker/, guests/ or demo/. Each item says
what Part 3 expects and the smallest fix suggested. Workarounds on Part 3's side are noted, so
nothing here blocks the local private-pool demo unless it says so.

| # | Owner | Severity | Short | Status (checked 2026-12-18) |
|---|---|---|---|---|
| 1 | Part 1 | **blocks cloud pools** | vc-worker has no S3/MinIO blob backend | **fixed** (main via PR #4; checked 2026-12-18, image d6dbc79b2fb0, DEV MODE): workers upload/download through MinIO with `BLOB_BACKEND=s3`, `S3_ENDPOINT`, `S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (opt. `S3_REGION`, `AWS_SESSION_TOKEN`); 5 jobs on all 3 pools done, 0 AccessDenied. Part 3 now passes these to compose workers and VMs (`results/e2e_dev_pools_20261218.log`) |
| 2 | Part 1 | **blocks verification across machines** | image IDs not reproducible (guest `Cargo.lock` not committed); fix: build the worker image once, push, everyone pulls it | **partly**: guest locks on main and ONE shared image built and pushed (`vc-worker:d6dbc79b2fb0` = main's worker/guests). But IDs still differ per machine (hash_loop: this image 32b35ca5, main's programs.json d6bca1e6, Part 1's laptop d6bca1e6, our 2026-12-12 image 41cb6c1c), so the image's programs.json is the one to use: see #20 |
| 3 | Eisha | wrong cost numbers | hourly rates are for n2d machines we can't run (N2D quota 0) | **fixed** (main 69ce475, checked 2026-12-13 13:45): all-in public 0.102, confidential 0.150; private 0.161 machine only (her stated choice) |
| 4 | Part 1 + Eisha | labelling | nothing records whether a task/job ran in dev mode (fake proofs) | **fixed** (main): vc-worker sends `dev_mode`; 2026-12-18 DEV MODE run: 33 of 33 tasks and all 5 jobs recorded `dev_mode` true (the `false` case only in Part 1's real runs, not re-run here) |
| 5 | Eisha + Part 3 | config drift | storage defaults differ: SeaweedFS + `vc-jobs` vs compose MinIO + `vc-blobs` | **fixed 2026-12-13** (main 12acb23): MinIO + `vc-blobs` |
| 6 | Eisha | minor | `api_url` / docs say port 8001; laptop compose and VM firewall use 8000 | **fixed 2026-12-13** (main 12acb23) |
| 7 | Eisha | minor | no Dockerfile / requirements file in control/ | **fixed 2026-12-13** (main 12acb23) |
| 8 | Part 1 | minor | worker marks itself busy only after popping a task (known limit, in Eisha's doc) | **fixed** (main): `processing:<id>` lists seen in use for all 3 local workers (private, vc-conf-local1, vc-public-local1) during the 2026-12-18 run; the #17 ACL allows BLMOVE/LMOVE/LREM |
| 9 | Part 1 | demo scope | no `fraud_check` guest; injection classifier not in `agent_safety_check` yet | **fixed** (main): guests `fraud_check` and `agent_safety_check` (classifier) are in the image; DEV MODE 2026-12-18: fraud_check 498 transactions, flagged 101 (= expected); agent_safety_check honest rent transfer `approve: true` |
| 10 | Part 1 | **blocks every job in the image** | `programs.json` in the worker image is mode 0600 root, the non-root worker can't read it | **fixed** (main): in image d6dbc79b2fb0 `/opt/vc/guests/programs.json` is root 0644, read by the default user uid 10001 with no override; `infra/compose.programs-fix.yml` deleted 2026-12-18 |
| 11 | Eisha | minor | no way to cancel a job: stuck low/medium jobs had to be cleared by hand | **fixed 2026-12-13** (main 12acb23) |
| 12 | Eisha | minor | `POST /events` has no timestamp field; events re-sent later get the receive time | **fixed 2026-12-13** (main 12acb23) |
| 13 | Part 1 | demo timing | a real prove at po2 19 is ~136 s per segment on the laptop; "safety check under a minute" can't hold | **partly**: no speed-up; Part 1 reworded the demo line to "about a minute" (67.2 s wall, real, 1 segment, their laptop). **Re-measured by Part 3 2026-12-19** (image d6dbc79b2fb0, compose, 1 private worker, Talha's laptop, REAL): agent_safety_check 69.3 s submit to receipt (prove 68.5 s); hash_loop prove 116-133 s per segment (`results/local_real_run.csv`). "About a minute" holds |
| 14 | Part 1 + Eisha | **lost tasks** | a task taken by a worker that dies quickly is never requeued, or only after the full lease (gaps in the lease watchdog) | **fixed** (main 69ce475; re-tested 2026-12-18 on main 49a6d7b, stub, `results/lease_check_stub_20261218.log`): kill 2 s after taking -> requeued +15.6 s, done +45.7 s by another worker; restart same id -> requeued +25.2 s (was 450 s). Part 1 BLMOVE now on main too |
| 15 | Part 1 (+ Eisha, done) | results labelling | dev-mode and unlabelled CSVs/logs in `bench/results/` (real proofs only); Part 1's branch adds more | **fixed** (main fec8ed5); 2026-12-18 `check_results.py` on merged part3-infra: 8 CSVs, 0 failing |
| 16 | Part 1 + Eisha | **pool isolation (S3)** | blob keys `jobs/<job_id>/...` carry no pool, so one MinIO user per pool limited to its prefix is impossible | **fixed** (both halves on main via PR #4; Part 3 per-pool MinIO users 2026-12-18): `minio/init.sh` makes `vc-private`/`vc-confidential`/`vc-public`, each GetObject/PutObject on `vc-blobs/<pool>/*` only (`results/minio_access_check.log`: own prefix ok; other pools, pool-less `jobs/`, list, delete, admin all DENIED); every VM / compose worker gets only its pool's key |
| 17 | Part 3 (+ Part 1 check) | **pool isolation (Redis)** | every VM got the one Redis password; task messages carry `enc_key_b64`, so a public VM could read private/confidential job keys | **fixed by Part 3** 2026-12-13 (local stub proof); Part 1 confirmed (b41a7fe, now on main); re-checked 2026-12-18 after the merge: vc-public NOPERM on q:private / q:confidential / foreign heartbeat, own pool works (`results/redis_acl_recheck_20261218.log`) |
| 18 | Part 1 | duplicate work | BLMOVE restart + watchdog requeue can run the same task twice | **fixed** (main be582c7): Part 1's real-proof evidence (`bench/results/idempotent_tasks.csv`); 2026-12-18 DEV MODE: a finished finalize pushed again was skipped (`existing, skipped`), control answered 200, job stayed done |
| 19 | Eisha | **stuck job** | an execute result `ok` with `segments` null: task marked done, then HTTP 500 (`graph.py` 113 `range(None)`); job stays `running` forever, nothing queued, watchdog never sees it | **open, not fixed on main** (re-checked 2026-12-18 on 49a6d7b: stub job `j_1bfa93ee`, HTTP 500 at `graph.py` line 122 `range(None)`, job `running` with nothing queued until cancelled). Nothing for it on any pushed branch; if Eisha has a fix it is not pushed |
| 20 | Part 1 | **receipts won't verify** | committed `guests/programs.json` is stale: agent_safety_check 9343addf (old guest), no fraud_check, hash_loop d6bca1e6; the pushed image (`vc-worker:d6dbc79b2fb0`) proves with agent_safety_check d961ff4b, fraud_check 0b48e365, hash_loop 32b35ca5 | open (filed 2026-12-18): Part 1 to commit the image's copy (`infra/extract_verifier.sh` puts it in `infra/.run/vc/programs.json`) so DemoBank and anyone verifying use the IDs the workers prove with. Part 3 did not edit guests/. **Confirmed 2026-12-19 on REAL receipts** (`results/receipts/`): agent_safety_check and hash_loop receipts are VALID with the image's programs.json and INVALID (exit 1) with `guests/programs.json` on main |
| 21 | Part 3 | **autoscaler blind** (laptop) | on a laptop with a native WSL `redis-server` on 127.0.0.1:6379, laptop-side scripts (autoscaler, recorder) read THAT empty Redis instead of the compose one: queues and workers always 0, so the autoscaler never scales up | **fixed for this laptop 2026-12-19**: `REDIS_HOST=<laptop Tailscale IP>` in `infra/.env` (compose Redis with password; `vc_common.redis_url`). Smallest general fix: `vc_common` should refuse a Redis that has no `worker:`/password (or compose could publish Redis on another port) |
| 22 | Part 3 (+ Eisha) | tasks delayed ~45 s; jobs can fail | scale-down race: the autoscaler deletes an idle VM by name, but its worker keeps taking tasks during the 30-50 s the delete takes; those tasks are requeued only when the heartbeat expires (seen 2026-12-19: 3 prove tasks, `heartbeat of vc-public-t6kk expired`, all jobs still VALID). Same during a rolling update (each replaced VM costs its task one attempt): 2026-12-19 run 1 lost 3 of 6 jobs when a tailnet blip then spent the 3rd attempt (`results/cloud_20261219/ops_scenarios.md`) | open: smallest fix in Part 3: stop the worker container (SIGTERM, finishes nothing new) before the delete, e.g. `gcloud compute ssh`-free: a `vc-drain=1` metadata flag the worker loop checks, or delete only after the heartbeat says idle twice and the queue is empty for one tick. Proposal for Eisha: a requeue caused by a planned replacement should not count as an attempt |
| 23 | Eisha (note) | latency | one FIFO queue per pool: a job's finalize task queues behind other jobs' prove tasks, so in a batch all jobs finish together (Normal 2026-12-19: 6 jobs on 3 VMs, min 555 s, max 565 s) | note only: a priority for join/finalize (e.g. `LPUSH` instead of `RPUSH` for them in `infra.push`) would let early jobs finish a round earlier |
| 24 | Eisha | medium job waits forever | `place()` sends medium to confidential even when that pool has 0 workers and cannot scale (`CONF_MAX_WORKERS=0`, as on 2026-12-19): job `j_31081f78` (medium, submitted 20:35, not by the cloud scripts) was still `queued` in `q:confidential` at 22:30 | open: smallest fix in `control/scheduler.py` `place()`: if `state["confidential"]["workers"] == 0` and private has a worker, upgrade medium to private with that reason (moving UP is allowed). 2026-12-20: once vc-conf-1 existed, `j_31081f78` ran there and finished VALID after 3 h 44 min in the queue (`results/cloud_20261219_r2/`); the fix still stands for when no confidential VM is up |

## Status check, 2026-12-13 (Part 3)

`git fetch` at 13:00: `origin/main` has Eisha's PR #5 (`12acb23`, merged into part3-infra locally as
`f1bd061`). Her summary `docs/part2-integration-fixes.md` is only on `origin/part2-integration-fixes`
(`ea95245`), not on main. Part 1's fixes are on `origin/part1-integration-fixes` (10 commits, not merged,
not built: per #2 the image is built once, after it is on main).

Verified on part3-infra + main (local compose, stub worker, control-api built from Eisha's pinned
`control/requirements.txt`):
- **#5 fixed:** `control/config.yaml` = MinIO `http://localhost:9000`, bucket `vc-blobs`, keys empty (set via
  env or Part 3's generated config); SeaweedFS and `control/s3.json` removed. Part 1's S3 backend reads
  `S3_ENDPOINT` / `S3_BUCKET` / `AWS_*`, so it uses the same MinIO + bucket whenever Part 3 passes them.
  Note: `blob_backend` still defaults to `local`; control plane and workers must switch to `s3` together.
- **#6 fixed:** `api_url: http://localhost:8000`; `GET :8000/metrics` 200. Part 3 no longer overrides api_url.
- **#7 fixed:** `control/requirements.txt` (pinned); Eisha's 19 tests pass with exactly those versions
  (`pytest control/tests`: 19 passed); `infra/control-api/Dockerfile` now installs from it.
- **#11 fixed:** live: low job `j_ed5feb8f` queued on q:public -> `POST /jobs/{id}/cancel` -> HTTP 200,
  `removed_from_queue: 1`, q:public 0, job `cancelled`; again -> `changed: false`; unknown job -> 404.
- **#12 fixed:** live: event posted with `ts` = 1 h ago is stored 3600 s in the past. The autoscaler now
  sends `ts` (top level) instead of `data.decided_at`; the dashboard only reads `decided_at` for older events.
- **#3 partly:** public 0.0966 (e2-standard-4 Spot) and confidential 0.142 (c2d-standard-4 0.1199 + SEV
  0.0219) are the machine-only prices this file listed. **Decision (Part 3 owner, 2026-12-13): job cost is
  all-in, machine + external IP + 20 GB pd-balanced disk.** Eisha, please set `rates_usd_per_hour` to:
  - public: **0.1024** = 0.0966 machine (Spot) + 0.0025 Spot external IP + 0.0033 disk
  - confidential: **0.1501** = 0.1199 machine + 0.0219 AMD SEV (4 x 0.005479) + 0.0050 external IP + 0.0033 disk
  - private: **0.1693** = 0.1610 on-demand e2-standard-4 equivalent + 0.0050 external IP + 0.0033 disk
  (same asia-south1 catalog prices as above, effective 2026-12-11; the SEV per-GB part is still unconfirmed).
- **#4 partly:** `GET /jobs/{id}` has `dev_mode` (null until workers send it; checked live); vc-worker
  sends it only on the Part 1 branch (`66b2f28`).
- **#14 open:** `control/leases.py` unchanged: a task popped by a worker that dies before the watchdog
  sees it busy still stays `queued` forever; a worker restarted under the same id is caught only by the
  lease. Part 1's BLMOVE (`4b94605`, branch only) requeues `processing:<id>` when a worker with the same
  id starts again; a worker that never comes back still needs the watchdog to read `processing:*`.

### Re-check, 2026-12-13 13:45 (Part 3): Eisha's PR #6

`origin/main` `cca47f0` (PR #6, commit `69ce475`) merged into part3-infra as `d8a9186`. She changed
`control/config.yaml` (rates), `control/leases.py` + `control/infra.py` (`queued_task_ids`), new
`control/tests/test_leases.py` (6 cases), docs (`docs/part2-integration-fixes.md` now on main).
- **#3 fixed:** `rates_usd_per_hour` public **0.102** (0.0966 + 0.0025 IP + 0.0033 disk), confidential
  **0.150** (0.1199 + 0.0219 SEV + IP + disk). Private stays **0.161**, machine only: her stated reason is that
  our own laptop has no external IP or cloud disk. That is consistent; the 0.1693 above is withdrawn.
- **#14 fixed on the control-plane side.** Local STUB test (compose, `infra/stub-worker` processes on
  q:public, real `POST /jobs` low jobs, 30 s stub tasks; plumbing only). Times are from the control
  plane's event table, kill times to 1 s (`infra/results/lease_check_stub.log`):

  | case | what was done | watchdog reason | requeued after | done after | redone by |
  |---|---|---|---|---|---|
  | a | `kill -9` worker 2 s after it took the task | heartbeat expired | 14.6 s | 44.6 s | another worker |
  | a' (gap 1) | task popped, no worker ever said busy | taken from the queue by a worker that died before its first heartbeat | 24.1 s | 54.1 s | another worker |
  | b (gap 2) | `kill -9` mid-task, restart under the same id | alive but no longer holds it (restarted?) | 25.6 s | 55.6 s | the restarted worker |

  Her claim (requeue after `orphan_grace_s` 20 s across 5 s checks; heartbeat expiry 15 s) holds: PASS.
  Gap 1 was "never", gap 2 was the full lease (450 s for a prove). Her 25 tests pass (pinned versions,
  password Redis db 15); my 19 autoscaler tests pass; one stub private task through compose reached
  `done`.
- **Still to watch (not a bug today):** once Part 1's BLMOVE (`4b94605`) is merged, a worker that restarts
  under the same id re-pushes its `processing:<id>` task while the watchdog also requeues it, so the task
  can run twice. Her docstring accepts that (idempotent tasks, first result wins); `processing:*` lists of
  workers that never come back are not cleaned up by anyone.

### Re-check, 2026-12-14 (Part 3)

`git fetch --all`: `origin/main` unchanged since `cca47f0` (already in part3-infra). New: 8 commits on
`origin/part1-integration-fixes` (issues 15-18 by Part 1, and `a40a504` = Eisha's #16 control-plane half,
pushed onto that branch) and a new branch `origin/part1-demo-agent` (demo agent). Neither is merged or built
here (#2: one image, after it is on main).

Eisha's fixes on main, re-checked on part3-infra (local compose, STUB worker, control-api from her pinned
`control/requirements.txt`):
- her 25 tests: `25 passed` (pytest 9.2.0 in the control-api image, compose Redis db 15);
- #6: `GET :8000/metrics` 200. #3: running API loads `{'private': 0.161, 'confidential': 0.15, 'public': 0.102}`.
  #5: running API: MinIO `http://minio:9000`, bucket `vc-blobs`, `blob_backend: local` (s3 waits for #1).
- #11: low job `j_e8a45260`: q:public 1 -> cancel HTTP 200 `removed_from_queue: 1` -> q:public 0, `cancelled`;
  again `changed: false`; unknown job 404. #12: event posted with `ts` = now - 3600 is stored 3601 s in the past.
- #4 control side: a worker that leaves `dev_mode` out gives `dev_mode: null` (high stub job `j_c1cdb174`).
- #14: `test_leases.py` in the 25 above; live stub evidence of 2026-12-13 stands (control code unchanged).
- my 19 autoscaler tests OK. No Part 3 workaround left for these; the dashboard still reads `decided_at`
  only for events stored before the #12 fix.
- **New #19:** that stub job's execute report got HTTP 500 (`TypeError: 'NoneType' object cannot be interpreted
  as an integer`, `graph.py` line 113); the task stayed done and the job `running` with nothing queued until
  cancelled. The stub never sends segments, so this is expected for it, but a real worker that sends `ok`
  without `segments` would hang a job the same way. Smallest fix: treat it as a failed execute
  (`retry_or_fail`) instead of crashing.

Part 1 branch, read only: #16 both halves present (`<pool>/jobs/<job_id>/...` in `control/graph.py` and
`vc-worker.rs`); #17 worker README lists exactly LMOVE, BLMOVE, SET EX, LREM, DEL (+ handshake) on
`q:<pool>`, `processing:<id>`, `worker:<id>` = the ACL in `redis/start.sh`; #15 branch bench/results passes
`check_results.py` except Eisha's `e3_dry.csv`, which only part3-infra has moved. The branch also edits
`bench/make_inputs.py` (Part 3's folder): to review when it is merged.
**Part 3 still to do once it is on main:** pass `BLOB_BACKEND=s3`, `S3_BUCKET` and per-pool MinIO keys to VMs
(`gcp/startup.sh` passes only `S3_ENDPOINT` today) and to compose workers; create the per-pool MinIO users.

### Re-check, 2026-12-18 (Part 3): PR #4 merged to main

`git fetch`: `origin/main` = `49a6d7b` (PR #4: `part1-integration-fixes`, which also carries Eisha's
`a40a504`, #16 control half), merged into part3-infra as `46e09f6`. Eisha's only new commit since
2026-12-14 is `a40a504` (control/graph.py, main.py, fake_worker.py, tests/test_api.py, docs: every
storage key is `<pool>/jobs/<job_id>/...`). Nothing for #19 is pushed anywhere.

Checked on the merged tree (local compose, STUB worker image = plumbing only, no proofs, no cloud):
- #3: running API loads `{'private': 0.161, 'confidential': 0.15, 'public': 0.102}`: PASS.
- #14 (`results/lease_check_stub_20261218.log`, times from the control plane's own event table):
  (a) kill -9 2.2 s after the worker went busy -> requeued +15.6 s (heartbeat expired), done +45.7 s by a
  second worker (30 s stub task); (b) kill -9 + restart under the same id -> requeued +25.2 s ("alive but no
  longer holds it"), done +55.2 s (was 450 s). Both match her claim (15 s heartbeat expiry / 20 s orphan
  grace, 5 s watchdog): PASS.
- Eisha's tests: `29 passed` (pytest 9.2.0 in the control-api image, compose Redis db 15). Autoscaler
  tests: 19 OK. `bench/check_results.py`: 8 CSVs, 0 failing.
- Stub high job `j_1bfa93ee` through the compose private pool: execute task `done` on
  `stub-private-881a716ffe8c-1`; input stored at `/blobs/private/jobs/j_1bfa93ee/input.bin` (#16 control
  half: PASS). The job then hit #19 (HTTP 500, `graph.py` line 122): **#19 still open**; job cancelled.
- #17 after the merge (`results/redis_acl_recheck_20261218.log`): still holds.
- Cloud: after the login, no VMs, MIGs, disks or addresses in the project.

### Re-check, 2026-12-18 later (Part 3): Part 1's fixes (PR #4), one shared image, per-pool MinIO users

**Image:** `infra/build_worker.sh` (CARGO_BUILD_JOBS=2) from part3-infra `d6dbc79b2fb0` (worker/ and guests/
byte-identical to main `49a6d7b`): 43.6 min (cargo step 2603 s), exit 0, peak 4.6 GB used of 9 GiB
(`free`, every 5 s; no swap). Pushed as `ghcr.io/abdurrafay2006/vc-worker:d6dbc79b2fb0` and `:latest`
(digest `sha256:c4651d21…`); anonymous pull works (no credentials: `docker pull` ok, manifest HTTP 200).
`infra/.env` `WORKER_IMAGE` = the sha tag. Program image IDs (from the image's programs.json, also printed by
the build): agent_safety_check `d961ff4bf4b24570…`, fraud_check `0b48e36557b207c0…`, hash_loop
`32b35ca5aa7b7de2…`. None match `guests/programs.json` on main (#20).

**Part 1 issues:** table above (#1, 2, 4, 8, 9, 10, 13, 15, 18). Evidence: `results/e2e_dev_pools_20261218.log`
(DEV MODE = FAKE proofs, logic only: 5 jobs, private x3 high, confidential medium, public low, all done
in about 1 s; receipts VALID only under RISC0_DEV_MODE; outputs decoded).

**`bench/make_inputs.py` (Part 1's change, Part 3's folder), reviewed:** matches both guests' `env::read`
order and types: safety = (String action, String policy, Vec<i32> weights [4096], i32 bias), fraud =
(Vec<i32> weights [29], i64 bias_s2 low word first, Vec<i32> n x 29). It checks sizes and i32 range before
packing. A scratch run gives fraud_check.bin 57,900 B (= 4 + 29x4 + 8 + 4 + 498x29x4), and the guest flagged
101 of 498 (= rows with `fixed` = 1 in test_transactions.json). No change needed. Small notes: it writes
`bench/inputs/` relative to the current folder (run it from the repo root, as its docstring says); 
`hash_loop.bin` is still 100 loops by default (1 segment).

**#16 per-pool MinIO users (Part 3):** see the #16 row and README "MinIO: one user per pool". The control API
moved from the shared `/blobs` volume to MinIO as root (`BLOB_BACKEND=s3`, default, in `.env`).


### Re-check, 2026-12-19 (Part 3 work done by Talha on his laptop, Rafay away, with his OK): first local REAL run

Branch `part3-first-cloud` off main `33fb55b` (#19 fix `98ef639` is on main). New `infra/.env` for this laptop
(new random Redis + MinIO passwords; cloud values still empty). Image `vc-worker:d6dbc79b2fb0` pulled (digest
`sha256:c4651d21…`, same as built); `extract_verifier.sh` -> image IDs agent_safety_check `d961ff4b…`, fraud_check
`0b48e365…`, hash_loop `32b35ca5…` (unchanged, #20).

Compose: Redis (per-pool users), MinIO (per-pool users), Eisha's control API, **1 real private worker**
(`RISC0_DEV_MODE=0`; the worker logged `dev_mode=false`). Jobs went through `POST /jobs` (`infra/local_real_run.py`), CPU and
memory sampled from `docker stats` every 5 s. All REAL proofs, every task result `dev_mode` false, all receipts VALID with
`vc-verify` + the image's programs.json. Single runs, not benchmarks: `results/local_real_run.csv` (+ `_samples.csv`,
`logs/`, `receipts/`, columns in `results/README_local_real_run.md`).

| job | what | prove per segment | joins | submit to receipt | worker CPU avg / peak (% of 12 threads) | worker memory peak |
|---|---|---|---|---|---|---|
| `j_dd4cd8b3` | hash_loop 400 loops, high | 133.3 / 128.8 / 123.0 / 131.8 s | 20.9 / 21.1 / 20.9 s | 580.6 s | 89.9 / 103.9 % | 4.55 GiB |
| `j_00d73433` | same again (run 2) | 116.6 / 116.8 / 117.2 / 115.6 s | 19.2 / 19.1 / 18.7 s | 523.6 s | 89.3 / 102.9 % | 4.58 GiB |
| `j_feb21f9f` | agent_safety_check, honest rent transfer, high | 68.5 s (1 segment) | none | **69.3 s** | 85.3 / 99.4 % | 2.17 GiB |

- Placement: both high -> private ("high never leaves private"); every object under `private/jobs/<job>/`. Run 2's MinIO
  listing while proving: `input.bin`, `journal.bin`, `seg/0..3.bin`, `rcpt/0..3.bin`, `rcpt/0-1.bin`, `rcpt/2-3.bin`, `receipt.bin`;
  at the end only `journal.bin` + `receipt.bin` are left (control plane cleanup).
- agent_safety_check output: `approve: true`, `verdict: 1`, policy_version 1.
- Peaks above 100 % of the machine are `docker stats` sampling jitter (it divides two snapshots), not real.
- #19 (on main now) was not triggered by these runs: every execute reported its segments.
- Nothing new for Part 1 or Part 2 from these runs.

---

### 1. vc-worker has no S3/MinIO blob backend (Part 1): blocks the cloud pools

- **What's missing:** `worker/src/blob.rs` only has the local-folder `BlobStore`; S3 is a TODO
  (worker/README.md, "Blob storage").
- **Effect:** a worker on a GCP VM can't read the input/segments the laptop wrote or hand its
  receipts back. Public and confidential pools can heartbeat and take tasks (tested with the stub)
  but can't prove real jobs. Locally it works only because the control API and the private
  workers share one Docker volume.
- **Part 3 expects:** an S3 backend selected by env, e.g. `BLOB_BACKEND=s3`, `S3_ENDPOINT`,
  `S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (path-style, region us-east-1).
  Compose already passes `S3_ENDPOINT`/`S3_BUCKET` to workers, VMs get `S3_ENDPOINT=http://<laptop
  tailscale ip>:9000`; key names can be whatever Part 1 picks, Part 3 will match them.
- **Smallest fix:** a second `BlobStore` impl in `blob.rs` (e.g. `rust-s3` or `aws-sdk-s3`) with the
  same key layout as the folder store, chosen by `BLOB_BACKEND`. MinIO in compose is ready and
  tested with a PUT/GET round trip (`infra/s3_check.py`). Eisha's `blob_backend: s3` then works
  unchanged.

### 2. Image IDs are not reproducible across machines (Part 1)

- **What's wrong:** guests' `Cargo.lock` files are gitignored, so every build resolves its own
  dependency versions and gets different ELFs. Committed `guests/programs.json` has `hash_loop`
  `d6bca1e6…`; Eisha's build got `5a8e6235…`; the image built here
  (`vc-worker:cbdb9ab17a7c`, 2026-12-12) has `hash_loop` `41cb6c1c…` and `agent_safety_check`
  `229ee246…` (committed file: `9343addf…`). Three builds, three different IDs.
- **Effect:** a receipt only verifies against the programs.json of the machine that built the
  worker. DemoBank, the verifier page and every pool must agree on one ID.
- **Part 3 workaround:** the verifier page and bench receipt checks use `vc-verify` and
  `programs.json` copied out of the same worker image (`infra/extract_verifier.sh`).
- **Fix agreed for the demo: build the worker image ONCE and push it; never rebuild per machine.**
  One image, `ghcr.io/abdurrafay2006/vc-worker:<git sha>`, is the single source of truth:
  - built once from a clean commit (`infra/build_worker.sh`, which builds `worker/Dockerfile`
    unchanged except `CARGO_BUILD_JOBS=2` in the build stage so it fits a 10 GB laptop), then pushed;
  - the laptop's private workers and every cloud VM pull that exact tag (`WORKER_IMAGE` in
    infra/.env); nobody runs `docker build` for the worker on their own machine;
  - `programs.json` and `vc-verify` for the verifier page, bench and DemoBank are copied out of the
    same image (`infra/extract_verifier.sh IMAGE`), so every image ID matches what the workers prove.
- **Ask to Part 1:** treat the pushed image as the release. When worker/ or guests/ change, build and
  push one new image tagged with the commit sha and tell Part 3 the tag; don't hand out IDs from a
  local build. Still worth doing so a rebuild gives the same IDs: commit the `Cargo.lock` of
  `guests/hashloop` and `guests/agent_safety` (both have `Cargo.lock` in their `.gitignore`;
  `canonical` and `fixedlin` already commit theirs), then regenerate the committed
  `guests/programs.json` from that image.

### 3. Metering rates are for machines we don't run (Eisha)

- **Where:** `control/config.yaml` → `rates_usd_per_hour`: private 0.169, confidential 0.2027,
  public 0.035, all for **n2d-standard-4**.
- **Why wrong:** the project's Mumbai quota for N2D is **0**, so Part 3 runs
  public = `e2-standard-4` Spot, confidential = `c2d-standard-4` + AMD SEV. Plan 2.6 says rates come
  from the machine types Part 3 uses. E2 / E3 cost results would be off (public by about 2.8x).
- **Prices** (Google Cloud Billing Catalog, asia-south1, effective 2026-12-11, machine only):
  - public `e2-standard-4` Spot: 4 × 0.01572 + 16 × 0.002106 = **0.0966** USD/h
  - confidential `c2d-standard-4`: 4 × 0.019512 + 16 × 0.002613 = 0.1199, + AMD SEV vCPU part
    4 × 0.005479 = **≈ 0.142** USD/h (SEV per-GB part not confirmed in the catalog)
  - private equivalent, on-demand `e2-standard-4`: 4 × 0.0261993 + 16 × 0.00351072 = **0.161** USD/h
  - per VM extra: external IP 0.0025 (Spot) / 0.005 (standard), 20 GB balanced disk ≈ 0.0033
- **Smallest fix:** update those three numbers (and the comments) in `control/config.yaml`.

### 4. Dev-mode (fake) proofs are not recorded anywhere (Part 1 + Eisha)

- **What's missing:** the task result (contract 3) has no field saying the worker ran with
  `RISC0_DEV_MODE=1`, and `job`/`task` have no column for it. A finished dev-mode job looks exactly
  like a real one in the API and SQLite.
- **Part 3 workaround:** the dashboard shows a DEV MODE banner from the running workers' env
  (`docker inspect`), and bench scripts only write a row after the receipt verifies with dev mode
  off. Neither marks old rows.
- **Seen 2026-12-12:** dev-mode job `j_dfd2d9cb` and real job `j_b5944b18` sit side by side in
  `job` with nothing telling them apart; once the dev-mode workers were stopped, the banner went
  away and the fake job looked real on the dashboard.
- **Smallest fix:** contracts Addition: optional `"dev_mode": true|false` in the task result (Part 1
  sets it from `zk::dev_mode()`), stored by Eisha as `task.dev_mode`, and `job.dev_mode = any(task)`.

### 5. Storage defaults differ (Eisha + Part 3, decide together)

- **Eisha's defaults:** `control/dev-compose.yml` SeaweedFS (`chrislusf/seaweedfs:latest`, unpinned),
  bucket `vc-jobs`, keys `vcadmin` / `vcadmin-secret` in `control/config.yaml` and `control/s3.json`.
- **Part 3 compose:** MinIO (Chainguard image pinned by digest), bucket `vc-blobs`, credentials from
  `infra/.env`. Part 3 overrides Eisha's config at runtime (`infra/make_control_config.py`), so
  nothing breaks today.
- **Smallest fix:** agree one store; if it's the compose one, Eisha's defaults could just document
  that compose overrides them (and the committed S3 keys shouldn't be reused anywhere real).

### 6. Port 8001 (Eisha, minor)

- `control/config.yaml` `api_url: http://localhost:8001` and docs/control-plane.md say 8001 (8000 was
  taken on Eisha's laptop). Compose runs the API on **8000** (the port Windows Firewall allows from the
  tailnet; VM startup scripts use it). Part 3's generated config sets `api_url` to 8000, so the CLI
  works with `VC_CONFIG=infra/.run/control.yaml`.
- **Smallest fix:** none required; optionally a note in docs/control-plane.md.

### 7. No Dockerfile / requirements file in control/ (Eisha, minor)

- Part 3 wrote `infra/control-api/Dockerfile` with the dependency list from
  docs/part2-status-and-integration.md (unpinned). If control/ gets a `requirements.txt`, Part 3 will
  install from it so versions match Eisha's.

### 8. Busy heartbeat after the pop (Part 1, known limit)

- `worker/src/bin/vc-worker.rs`: the worker BLPOPs, then sets `state: busy`. A worker killed in
  between loses that task until a lease notices (Eisha lists this in her doc).
- **Smallest fix:** `BLMOVE q:<pool> → processing:<worker>` (or heartbeat busy before the pop); not
  needed for the demo.

### 9. Demo scope (Part 1)

- No `fraud_check` guest: E3's medium jobs run `hash_loop` instead (`bench/e3_dry.py` says so).
- `agent_safety_check` doesn't run the injection classifier yet; DemoBank's certified model hash must
  stay empty until it does (weights ready in `guests/agent_safety/weights.json`).

### 10. programs.json unreadable inside the worker image (Part 1): every job fails

- **Found:** first job on `vc-worker:cbdb9ab17a7c` (2026-12-12) failed at execute:
  `read /opt/vc/guests/programs.json (...): Permission denied (os error 13)`.
- **Why:** `worker/scripts/make_programs_json.sh` writes to `mktemp` (mode 0600) and `mv`s it into
  place, so the file keeps 0600. In the image it's owned by root, and `vc-worker` runs as
  `USER worker` (uid 10001). On a dev laptop the same user builds and runs it, so it never showed.
  Same on every pool (laptop compose and VMs).
- **Part 3 workaround (laptop only, REMOVED 2026-12-18: not needed since image d6dbc79b2fb0):** `infra/compose.programs-fix.yml` bind-mounts the copy that
  `infra/extract_verifier.sh` pulled out of the same image (byte-identical, checked with `cmp`, same
  image IDs), made world-readable. Use
  `docker compose -f docker-compose.yml -f compose.programs-fix.yml up -d`. VMs don't have it.
- **Smallest fix:** `chmod 644 "$GUESTS/programs.json"` after the `mv` in make_programs_json.sh
  (or `chmod a+r /out/guests/programs.json` in worker/Dockerfile), then build + push one new image
  (issue 2). Part 3 then deletes the override file.

### 11. No way to cancel a job (Eisha, minor)

- With no public/confidential workers (laptop-only test), a low and a medium job stay `queued`
  forever. There's no `DELETE /jobs/{id}` or CLI command, so Part 3 cleared the two test jobs by
  hand: `LREM` from `q:public` / `q:confidential`, and `status='failed'` with a reason in `job`/`task`
  (written from inside the control-api container; the DB belongs to uid 10001).
- **Smallest fix:** `POST /jobs/{id}/cancel`: remove its queued tasks from Redis, mark job + tasks
  `cancelled`, log an event.

### 12. `POST /events` has no timestamp (Eisha, minor)

- `EventIn` is `{kind, message, data}`; `ts` is set when the API receives it. The autoscaler keeps
  events in a local outbox while the API is down and re-sends them later, so they got the re-send
  time (seen: two "Redis refused" errors from an earlier run arrived stamped 2026-12-12 23:45).
- **Part 3 workaround:** the autoscaler puts the real decision time in `data.decided_at`; the
  dashboard shows that as the time and keeps the receive time as `received_ts`.
- **Smallest fix:** optional `ts: float | None` in `EventIn`, used when given.

### 13. Demo timing: real proving is far slower than the demo script assumes (Part 1)

- **Measured** (REAL proof, job `j_b5944b18`, 2026-12-12, laptop, private pool, 1 worker,
  `hash_loop` 400 loops = 4 segments at po2 19): prove 136.1 / 136.8 / 136.9 / 137.3 s per segment,
  joins ~20 s each, 607 s in total. Receipt verified VALID with dev mode off.
- The private pool can run only **1 worker** on the laptop (a prove peaks at ~4.5 GB; Docker has
  9.7 GB), so segments can't run in parallel there.
- **Effect:** the demo script's "safety check under a minute on the private pool" can't hold: even a
  1-segment job at po2 19 is ~136 s for the prove alone.
- **Options:** size the safety check to 1 segment at a smaller po2; use pre-generated receipts for
  the live demo (verified on stage with vc-verify); or present the latency honestly.

### 14. A task taken by a worker that dies is lost or requeued late (Part 1 + Eisha) - Part 2 side FIXED 2026-12-13, see re-check above

- **Seen (live STUB test, 2026-12-13, plumbing only):** `infra/results/autoscale_live_stub_tasks.csv`, task
  `stub-t-114719-conf-0`:
  ```
  11:47:19  queued              (pushed to q:confidential)
  11:48:23  left_queue_unseen   (popped, no busy heartbeat yet: issue 8 window)
  11:48:25  busy on stub-vc-conf-1
  11:48:29  not_busy            (4 s into a 60 s task; no POST /tasks/.../done ever arrived)
  ```
  The worker container was killed by our own VM startup script on a restart (Part 3 bug, now fixed in
  `infra/gcp/startup.sh`: `--restart on-failure`). But any worker can die like this: Spot preemption,
  OOM kill, a crash. Stub tasks aren't in the control DB, so the lease watchdog didn't apply here; the
  two gaps below are from reading `control/leases.py`, **not yet tested with a real job**.
- **Gap 1, task never requeued:** the watchdog (every 5 s) only marks a task `running` when it sees a
  busy heartbeat naming it. A worker that pops a task and dies before the watchdog sees it (or before it
  even sets busy, issue 8) leaves the task `queued` in the DB but gone from Redis. Nothing times out a
  `queued` task, so the job waits forever. Our task was busy for only about 4 s.
- **Gap 2, requeued only after the full lease:** a restarted worker reuses the same worker id
  (`--id <vm name>`), so "heartbeat of X expired" never fires. Only the lease deadline catches it:
  3 x expected = 450 s for a prove.
- **Smallest fixes:**
  - Part 1: take tasks with `BLMOVE q:<pool> processing:<worker_id>` (and remove from it after
    `/done`) instead of BLPOP, so a popped task is never invisible (also fixes issue 8). Optionally add
    a per-process `run_id` to the heartbeat so a restarted worker is seen as a new one.
  - Eisha: in the watchdog, requeue a task still `queued` in the DB that is neither in `q:<pool>` nor
    in a `processing:*` list (nor in any busy heartbeat) for more than ~2 x the heartbeat expiry; and
    treat a heartbeat whose `task_id` changed or went idle without a `/done` as a dead task.
- **Part 3 meanwhile:** the autoscaler now never removes a busy VM (stop/delete only idle ones, by name),
  so scale-down itself can't cause this.

### 15. Dev-mode and unlabelled data in `bench/results/` (Part 1; Eisha's part done)

- **Rule (Part 3 owner):** `bench/results/` holds real proofs only. Fake, stub and dev-mode data go to
  `infra/results/`. `bench/check_results.py` enforces it: a CSV fails if a row has fake/stub/dev workers,
  `dev_mode` true or unknown, `mode=dev`, or no dev-mode label at all.
- **Run 2026-12-13 on part3-infra (= main + Part 3):** 7 CSVs, 5 fail, all from Part 1 commits:
  ```
  FAIL day1_hashloop.csv          12 of 17 rows: mode=dev
  FAIL e2e_tasks.csv              39 of 51 rows: mode=dev
  FAIL split_merge_steps.csv      61 of 80 rows: mode=dev
  FAIL e5_laptop_preview.csv       2 of 2 rows: no dev-mode label (the script unsets RISC0_DEV_MODE, so
  FAIL e5_laptop_preview_status.csv 9 of 9 rows: no dev-mode label    the runs are real, but the file doesn't say)
  ```
  Logs: `bench/results/logs/agent_safety_dev.log` and `e2e_dev_worker_*.log` are dev-mode runs too.
- **Part 1's branch `part1-integration-fixes` adds more** (dev rows in `e2e_tasks.csv`, 7 new
  `logs/e2e_dev_worker_*.log`). **Change the paths before merging it.**
- **Smallest fix (Part 1):** write dev-mode rows and logs to a separate place (e.g. `worker/results/dev/` or
  `infra/results/`) and keep only `mode=real` rows in `bench/results/`; add `mode` (or `dev_mode`) to the two
  E5 preview summaries. Part 3 does not edit Part 1's data files.
- **Eisha (done by Part 3, 2026-12-13):** `e3_dry.csv` (fake workers) moved to `infra/results/e3_dry.csv`
  (label `workers=fake` kept), `bench/e3_dry.py` now writes there. `docs/part2-status-and-integration.md`
  still names the old path.

### 16. Blob keys carry no pool: S3 access can't be limited per pool (Part 1 + Eisha)

- **Goal (Part 3):** one MinIO user per pool (private, confidential, public), each allowed only its pool's
  prefix in `vc-blobs`; a public Spot VM gets only the public user's keys.
- **Why it can't be done today:** every object of every job is `jobs/<job_id>/...`, whatever its pool:
  - control plane: `control/graph.py` `input_key` / `seg_key` / `rcpt_key` (lines 9-11), the execute
    `output_key` `jobs/<id>/journal.bin` (25), finalize `jobs/<id>/receipt.bin` (122), `delete_prefix(f"jobs/{id}/")`;
  - worker (branch `part1-integration-fixes`): `vc-worker.rs` builds `jobs/{job}/seg/{i}.bin` (line 142) and
    `jobs/{job_id}/journal.bin` (116-117) itself, from the job id only (contracts addition 5).
  A MinIO policy can only match key prefixes, and nothing in the key says which pool owns it.
- **Smallest fix:** put the pool first: `<pool>/jobs/<job_id>/...` (e.g. `public/jobs/j_12/seg/3.bin`).
  Eisha: the three key functions + `delete_prefix`; Part 1: build seg/journal keys from the task's `pool`
  field (or take a `prefix` in the execute task message); both: update contract 2 + addition 5. A job's
  tasks all run in `job.pool`, so one prefix per job is enough. Then Part 3 creates the three users with
  `s3:GetObject/PutObject/DeleteObject` on `arn:aws:s3:::vc-blobs/<pool>/*` (+ ListBucket with that prefix),
  keys in `infra/.env` only, and gives each VM only its pool's keys.
- Part 3 is not working around this (no per-job copies, no proxy).

### 17. Every VM can read every queue, including per-job encryption keys (Part 3; Part 1 to check) - FIXED 2026-12-13

- **Found 2026-12-13 while checking #16:** all VMs get the same `REDIS_PASSWORD` (`gcp/startup.sh`
  `REDIS_URL`), so a public Spot VM can `LRANGE q:private` / `q:confidential`. Those messages carry
  `enc_key_b64` (contract 2), the AES key of high/medium jobs. With it and blob access (any S3 key today,
  see #16) the encrypted input and segments can be decrypted. Per-pool S3 users alone would not stop
  this: the key travels through Redis.
- **Smallest fix (Part 3, infra):** Redis 7 ACL users per pool, e.g. user `public` allowed only
  `~q:public ~processing:* ~worker:*` with the list/string commands a worker needs (BLMOVE, LMOVE, LREM,
  SET, DEL...), the control plane keeping the default user; VMs get only their pool's Redis user.
  Part 1: confirm the full list of keys and commands vc-worker uses (the worker id prefix in
  `processing:<id>` / `worker:<id>` could be tightened to `~processing:vc-public-*`).
- **Fixed (Part 3, 2026-12-13, approved):** `infra/redis/start.sh` (compose redis entrypoint) creates
  users `vc-private`, `vc-confidential`, `vc-public` (passwords `REDIS_PASSWORD_<POOL>` in `infra/.env`;
  only SHA-256 hashes go into the ACL file, inside the container). Each may use only
  `~q:<pool> ~worker:<prefix>* ~processing:<prefix>*` (+ the same with `stub-`), prefixes `private-`,
  `vc-conf-`, `vc-public-` (= the VM names Part 3 passes as `--id`), and only the commands
  `SET DEL BLPOP BLMOVE LMOVE LREM` (+ PING/AUTH/HELLO/SELECT/CLIENT SETNAME|SETINFO). The default user
  (`REDIS_PASSWORD`) stays on the laptop: control plane, autoscaler, recorder. `lib.sh vm_metadata POOL`
  now puts only `vc-redis-user=vc-<pool>` + that pool's password on a VM; `gcp/startup.sh` builds
  `redis://vc-<pool>:...@`; the compose worker uses `vc-private`.
- **Proof (local compose, STUB worker, plumbing only; `infra/results/redis_acl_check_stub.log`):**
  ```
  operation                                    vc-private  vc-confidential   vc-public
  take from q:private (BLMOVE)                     ok          NOPERM          NOPERM
  take from q:confidential (BLMOVE)              NOPERM          ok            NOPERM
  take from q:public (BLMOVE)                    NOPERM        NOPERM            ok
  write heartbeat of another pool's worker id    NOPERM        NOPERM          NOPERM
  LRANGE any queue / GET other heartbeat / SCAN / KEYS / CONFIG GET / FLUSHALL / ACL LIST: NOPERM for all
  ```
  Redis's answer to vc-public on q:private: `No permissions to access a key`. End to end as vc-public:
  stub worker `--id vc-public-acltest` took low job `j_e5ebb0df` from q:public -> task `done`, 0 permission
  errors; compose private worker as vc-private -> high job `j_3a2259d9` `done`; a vc-public worker started
  with `--id private-evil` can't write its heartbeat. The real image `vc-worker:cbdb9ab17a7c` (main, BLPOP,
  redis-rs) logs in as vc-public, heartbeats and listens on q:public (idle only; no task run).
- **Part 1, please confirm:** the branch's `BLMOVE q:<pool> processing:<id>`, `LMOVE` and `LREM` are
  allowed (tested above with redis-py, not with the branch binary), and tell Part 3 if vc-worker ever
  uses another key or command. Worker ids must keep starting with the VM name (`--id`).
- **Left (integrity only, no secrets; Eisha):** a VM can still put any `"pool"` / `"task_id"` inside its
  own heartbeat; the control plane trusts the JSON. Smallest fix: ignore a heartbeat whose `pool` doesn't
  match its id prefix. And #16 (S3 per-pool keys) is still open; VMs get no MinIO keys yet.

---

## What matches (no action needed)

Queue names, task message fields, `POST /tasks/{id}/done` payload, heartbeat key/interval/expiry,
`segment_po2` default 19, encryption format and the key rule (every non-public job gets a key; the
worker refuses non-public execute/prove without one), join order, finalize input, receipt/journal
keys. Details in the contract table in the Part 3 report.
