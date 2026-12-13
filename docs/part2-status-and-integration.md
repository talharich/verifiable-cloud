# Part 2 (Control Plane): status, integration with Part 1, and what's left

Updated Dec 13, 2026. Branch `part2-integration-fixes` (the integration work merged in PR #2 from `part2-control-plane`). Covers Part 2 of the 1-week plan and its integration with Part 1 (`vc-worker`, guests, `vc-verify`).

**In one line:** the control plane now drives Talha's real `vc-worker` end to end on one laptop. A high job was **really proven** (2 segments, encrypted, joined, finalized) and `vc-verify` says **VALID**. Next come the cloud pools, which need an S3 backend in `vc-worker`, and the missing pieces listed in section 3.

---

## 1. What is done

### Part 2 plan items

| Plan item | Status | Evidence |
| --- | --- | --- |
| 2.0 Fraud model (Kaggle, logistic regression, 2^16 fixed point) | Done | Fraud recall 0.918, precision 0.059; fixed point matches sklearn on **100%** of 56,962 test rows. `guests/fraud/weights.json`, `test_transactions.json` (98 fraud + 400 normal) |
| 2.0 Safety classifier (deepset/prompt-injections) | Done | Injection precision 0.978, recall 0.733; fixed-point agreement **100%**. `guests/agent_safety/weights.json`, `test_strings.json`. See `docs/models.md` |
| 2.1 API + SQLite + fake worker | Done | `control/main.py`, `control/db.py` (`job`, `task`, `worker`, `event`), `control/fake_worker.py` |
| 2.2 Splitter + join tree | Done, **with the real worker** | Real job: 1 execute, 2 prove, 1 join, 1 finalize. Dev mode: 4 and 9 segment jobs. Tree unit-tested for N = 1..64 |
| 2.3 `place()`, 3 modes, logged reasons | Done | 12 unit tests (never downgrades); every placement reason is logged in `event` |
| 2.4 Leases, heartbeats, retries | Done, re-test pending | A worker killed mid-prove had its task requeued (attempt 2). See section 3 |
| 2.5 Per-job AES-256-GCM keys | Done, **with the real worker** | vc-worker decrypted the input and segments with the control plane's key. Afterwards: no key in SQLite, `jobkey:*` empty, only `receipt.bin` and `journal.bin` left |
| 2.6 Metering + `vc` CLI | Done | Real job: 646 s proof time, USD 0.0303 / PKR 8.43, split by task kind |

### Integration with Part 1 (Dec 12, on the laptop, WSL2 Ubuntu)

Setup: control plane + Redis + `vc-worker` in WSL, sharing one blob folder. The toolchain is RISC Zero 3.1.0, the same versions as `worker/Dockerfile`.

| Run | Job | Result |
| --- | --- | --- |
| Dev mode | hash_loop, 400 loops, **high** → private | 4 segments: 4 prove, 3 join, finalize. vc-verify VALID; hash `d2115d6a…` equals Talha's Task 2 |
| Dev mode | agent_safety_check, **high** → private | 9 segments, journal `approve: true`. The action, policy and model hashes **equal `demo/common/canonical.py`** |
| Dev mode | hash_loop, 100 loops, **low** → public (no key) | 1 segment, VALID |
| **Real** | hash_loop, 200 loops, **high** → private | 2 segments. Prove 349.8 s + 262.3 s, join 33.8 s, finalize < 0.1 s, total **647 s**. Real succinct receipt 223,382 B, **vc-verify VALID** (`dev_mode_verifier: false`) |

The real proves took 262–350 s per segment, against Talha's 113 s. The laptop was not idle during this run. Proper numbers come from the cloud VMs.

### Changes made to fit Part 1 (all in this branch)

| Change | Why |
| --- | --- |
| **Contract additions 5–8 accepted**: finalize gets `input_key` = root receipt; `segment_po2` on execute (default 19); input blobs use the segment encryption format; safety journal layout | Talha's proposals; they are sensible and were needed |
| Every job **outside the public pool** gets an AES key | vc-worker refuses a private/confidential task without a key. Low jobs upgraded by `place()`, and `all_private` mode, would otherwise fail |
| `blob_backend: local` (shared folder = the worker's `BLOB_DIR`), S3 still selectable | vc-worker only has a local-folder store today |
| `policy.json` in the guest's format (`policy_version`, `max_amount_pkr` 20000, `allowed_recipients` [ACC-2042, ACC-3003], `allowed_action_types` [transfer]) | The guest rejects any other fields |
| `expected_seconds`: prove 150 s, join 25 s (leases are 3x) | From Talha's real laptop numbers; 60 s would have requeued every real prove |
| SQLite WAL + 30 s busy timeout | Fixed "database is locked" 500 errors on worker callbacks under concurrent requests |
| `bench/make_inputs.py`: real guest inputs; E3 substitutes `hash_loop` for programs not yet in `programs.json` | E3 previously sent random bytes |

FNV-1a word hashing for the classifier still stands. The SeaweedFS store, bucket `vc-jobs` and port 8001 were replaced on Dec 13 by the team stack's MinIO, `vc-blobs` and 8000 (see below).

### Part 2 items from `infra/INTEGRATION_ISSUES.md` (fixed Dec 13)

| # | Issue | Fix |
| --- | --- | --- |
| 3 | Rates were for n2d machines (N2D quota is 0) | `rates_usd_per_hour`, all-in per worker VM (machine + external IP + 20 GB disk): public 0.102 (e2-standard-4 Spot 0.0966 + 0.0025 + 0.0033), confidential 0.150 (c2d-standard-4 + AMD SEV 0.142 + 0.005 + 0.0033), private 0.161 (on-demand e2-standard-4 machine price; our own machine has no IP or cloud disk). asia-south1 catalog prices from Part 3. Cost numbers produced before this change used the old rates |
| 4 | Dev-mode (fake) proofs not recorded | Optional `dev_mode` in the task result (contracts addition 9), stored in `task.dev_mode`; `job.dev_mode` is true if any task said true, null if none said either way. Shown in `GET /jobs/{id}` and `/cost`. The fake worker reports `true`. **vc-worker still has to send it (Part 1)** |
| 5 | Storage defaults differed from compose | Defaults now match `infra/docker-compose.yml`: MinIO at :9000, bucket `vc-blobs`, no committed keys (set `VC_S3_ACCESS_KEY` / `VC_S3_SECRET_KEY` or use the generated config). SeaweedFS and `control/s3.json` are removed; `control/dev-compose.yml` is Redis-only for working on control/ alone |
| 6 | Port 8001 vs 8000 | `api_url` defaults to 8000; `VC_API_URL` overrides it where 8000 is taken |
| 7 | No requirements file | `control/requirements.txt` (pinned, tested together) and `control/requirements-dev.txt` (tests + training). `infra/control-api/Dockerfile` can install from it |
| 11 | No way to cancel a job | `POST /jobs/{id}/cancel` and `vc cancel <job>`: queued tasks removed from Redis, job and open tasks `cancelled`, key and objects erased, `cancel` event. A late result from a task that was running is ignored and its output deleted |
| 14 | Lease gaps: a worker dying within ~5 s of taking a task left it stuck forever; a worker restarted under the same id made its task wait the full lease (450 s for a prove) | The watchdog also requeues (a) a queued task that is in no Redis queue and named by no heartbeat, and (b) a running task whose worker is alive but no longer names it. Both only after `orphan_grace_s` (20 s, above the 15 s heartbeat expiry) across checks, so a worker between BLPOP and its busy heartbeat is never mistaken for a lost one. Dead heartbeats and expired leases work as before |
| 12 | `POST /events` had no timestamp | Optional `ts`; without it `data.decided_at` is used (so the autoscaler needs no change), else the receive time |

Also fixed while doing these: when a job failed after 3 attempts, its other open tasks stayed queued and their late results were still processed (they could push joins or a finalize for a dead job). They are now marked failed, removed from the queue, and late results are ignored. Existing `vc.db` files get the new columns automatically at API start. Tests: 19 pass, including API tests for the migration, dev_mode, cancel and event timestamps (`control/tests/test_api.py`, needs a local Redis; it uses database 15).

---

## 2. For Talha: findings from the integration

1. **Image IDs are not reproducible across machines.** Built here, the image IDs are `hash_loop` `5a8e6235…` and `agent_safety_check` `2d201d61…`. Yours are `d6bca1e6…` and `9343addf…`. Cause: `.gitignore` excludes `Cargo.lock`, so every machine resolves its own dependency versions. The bank, `vc-verify` and every pool must agree on one ID, so please **commit the `Cargo.lock` files**, or build the ELFs once and ship them in the worker image. For local testing I keep this machine's IDs in an ignored `guests/programs.local.json`; `guests/programs.json` is untouched.
2. **S3 backend in vc-worker** (the TODO in `src/blob.rs`) is the blocker for the cloud pools. A worker on a GCP VM can't read the laptop's folder. The control plane already speaks S3 (`blob_backend: s3`, the compose MinIO, bucket `vc-blobs`, path-style).
3. **The safety guest's model bytes are expensive.** Passing the 18 KB weights file as `Vec<u8>` costs one 4-byte word per byte, which turned the safety job into 9 segments (about 4.5M cycles). When the classifier goes in, pass the weights as `Vec<i32>` (4096 words) and the bias separately, and hash those.
4. **The injection classifier is still a TODO in the guest.** The weights and rules are ready in `guests/agent_safety/weights.json` (FNV-1a 32 over lowercase `[a-z]+` tokens, `% 4096`, sum of weights + bias ≥ 0 means injection). The expected scores are in `test_strings.json`. Who writes it: decide between us.
5. **No `fraud_check` guest yet.** E3's three medium jobs need it; until then E3 runs `hash_loop` in its place and says so in the CSV. `guests/fraud/weights.json` uses Q16 weights with the bias at scale 2^32, and `test_transactions.json` gives the expected `fixed` verdict for 498 rows.
6. The worker and the control plane agree on everything else: queue names, heartbeat, segment and receipt keys, join order (left = earlier segments), encryption format, and `segment_po2` default 19.

---

## 3. What is left

### Part 2

- [x] **E3 dry run** on fake workers (Dec 12): `infra/results/e3_dry.csv`, 90 of 90 jobs done. `secrets_seen_by_untrusted` is **5 / 0 / 0** for all_public / all_private / hybrid in all 3 runs. Only that column is a real result; time and cost come from fake workers at 50x speed (about 72 / 145 / 44 s per run, with hybrid fastest because it uses all three pools). `fraud_check` ran as `hash_loop` until its guest exists.
- [ ] **Clean re-run of the preemption test** with the real worker: kill `vc-worker` mid-prove and watch the task requeue on heartbeat expiry and finish on a second worker.
- [ ] Push `part2-control-plane` and open a PR into `main` (Eisha).
- [ ] Check the deepset/prompt-injections licence before anything is published.
- [ ] Real E3 on the cloud pools (→ `bench/results/e3.csv`).
- [ ] Report chapters: architecture, scheduler, results.

### Part 1 / Part 3 (from section 2)

- [ ] Reproducible image IDs (commit `Cargo.lock`).
- [ ] S3 backend in vc-worker.
- [ ] Injection classifier in `agent_safety_check`, then fill DemoBank's certified model hash.
- [ ] `fraud_check` guest.
- [ ] Cloud pools, autoscaler (`POST /events` with `kind: scaling`), dashboard on `control/vc.db`.

### Known limits for the report

- A worker killed between popping a task and its first busy heartbeat costs about 20 s (`orphan_grace_s`) before the task is requeued; it used to stay queued forever (#14). vc-worker marking itself busy before the pop (#8) would remove even that.
- The control plane does not check `program` against `programs.json`; an unknown program fails on the worker and is retried 3 times.
- A worker that holds a key sees the secret: a prove task decrypts its segment, which contains guest memory. This is why a job never leaves its pool.
- No auth on the API or Redis. Reachable only on the laptop or over Tailscale.

---

## 4. How to run the integration (laptop, WSL2 Ubuntu)

One-time setup:

```bash
sudo apt install -y build-essential pkg-config libssl-dev python3-venv redis-server
sudo systemctl disable --now redis-server          # we run our own, without persistence
curl -L https://risczero.com/install | bash && rzup install cargo-risczero 3.1.0 && rzup install r0vm 3.1.0
(cd worker && cargo build --release --bins)       # about 35 min the first time
worker/scripts/make_programs_json.sh && cp guests/programs.json guests/programs.local.json && git checkout guests/programs.json
python3 -m venv .venv && .venv/bin/pip install -r control/requirements-dev.txt
.venv/bin/python bench/make_inputs.py
```

Each session:

```bash
redis-server --save "" --appendonly no --daemonize yes
.venv/bin/python -m uvicorn control.main:app --host 127.0.0.1 --port 8000 &
CONTROL_URL=http://127.0.0.1:8000 BLOB_DIR=$PWD/blobs PROGRAMS_JSON=$PWD/guests/programs.local.json \
  RISC0_DEV_MODE=1 worker/target/release/vc-worker --pool private --id priv-1 &     # drop RISC0_DEV_MODE for real proofs
.venv/bin/python -m control.cli submit --program hash_loop --input bench/inputs/hash_loop.bin --sensitivity high --wait
.venv/bin/python -m control.cli receipt <job_id>
worker/target/release/vc-verify <job_id>.receipt.bin --program hash_loop --programs guests/programs.local.json
```

Interfaces (endpoints, Redis keys, object keys, contracts): `docs/control-plane.md`.
