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

---

## What matches (no action needed)

Queue names, task message fields, `POST /tasks/{id}/done` payload, heartbeat key/interval/expiry,
`segment_po2` default 19, encryption format and the key rule (every non-public job gets a key; the
worker refuses non-public execute/prove without one), join order, finalize input, receipt/journal
keys. Details in the contract table in the Part 3 report.
