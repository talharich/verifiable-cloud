# Integration issues: Part 3 (infra, dashboard, bench) against Part 1 and Part 2

Found while wiring part3-infra to `main` at `a2ccf5c` (Eisha's PR #2 merged; Part 1 = PR #1,
nothing newer pushed). Part 3 did not edit control/, worker/, guests/ or demo/. Each item says
what Part 3 expects and the smallest fix suggested. Workarounds on Part 3's side are noted, so
nothing here blocks the local private-pool demo unless it says so.

| # | Owner | Severity | Short |
|---|---|---|---|
| 1 | Part 1 | **blocks cloud pools** | vc-worker has no S3/MinIO blob backend |
| 2 | Part 1 | **blocks verification across machines** | image IDs not reproducible (guest `Cargo.lock` not committed); fix: build the worker image once, push, everyone pulls it |
| 3 | Eisha | wrong cost numbers | hourly rates are for n2d machines we can't run (N2D quota 0) |
| 4 | Part 1 + Eisha | labelling | nothing records whether a task/job ran in dev mode (fake proofs) |
| 5 | Eisha + Part 3 | config drift | storage defaults differ: SeaweedFS + `vc-jobs` vs compose MinIO + `vc-blobs` |
| 6 | Eisha | minor | `api_url` / docs say port 8001; laptop compose and VM firewall use 8000 |
| 7 | Eisha | minor | no Dockerfile / requirements file in control/ |
| 8 | Part 1 | minor | worker marks itself busy only after popping a task (known limit, in Eisha's doc) |
| 9 | Part 1 | demo scope | no `fraud_check` guest; injection classifier not in `agent_safety_check` yet |
| 10 | Part 1 | **blocks every job in the image** | `programs.json` in the worker image is mode 0600 root, the non-root worker can't read it |
| 11 | Eisha | minor | no way to cancel a job: stuck low/medium jobs had to be cleared by hand |
| 12 | Eisha | minor | `POST /events` has no timestamp field; events re-sent later get the receive time |
| 13 | Part 1 | demo timing | a real prove at po2 19 is ~136 s per segment on the laptop; "safety check under a minute" can't hold |
| 14 | Part 1 + Eisha | **lost tasks** | a task taken by a worker that dies quickly is never requeued, or only after the full lease (gaps in the lease watchdog) |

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
- **Part 3 workaround (laptop only):** `infra/compose.programs-fix.yml` bind-mounts the copy that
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

### 14. A task taken by a worker that dies is lost or requeued late (Part 1 + Eisha)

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

---

## What matches (no action needed)

Queue names, task message fields, `POST /tasks/{id}/done` payload, heartbeat key/interval/expiry,
`segment_po2` default 19, encryption format and the key rule (every non-public job gets a key; the
worker refuses non-public execute/prove without one), join order, finalize input, receipt/journal
keys. Details in the contract table in the Part 3 report.
