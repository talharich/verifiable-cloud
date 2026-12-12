# Part 2 (Control Plane): status, what's left, and how Talha integrates

Updated Dec 10, 2026. Covers Part 2 of the 1-week plan and the 12-step control-plane guide.

**In one line:** the control plane is built and runs end to end on a laptop against fake workers. Integration now needs Talha's real `vc-worker`, `programs.json` and the cloud pools. Real workers can only connect through the frozen contracts (with one small addition, `segment_po2`, described below).

---

## 1. What is done

### Plan items (Part 2)

| Plan item | Status | Evidence |
| --- | --- | --- |
| 2.0 Fraud model (Kaggle, logistic regression, 2^16 fixed point) | Done | Fraud recall 0.918, precision 0.059; fixed point matches sklearn on **100%** of 56,962 test rows. `guests/fraud/weights.json` and `test_transactions.json` (98 fraud + 400 normal rows) |
| 2.0 Safety classifier (deepset/prompt-injections) | Done | Injection precision 0.978, recall 0.733; fixed-point agreement **100%**. `guests/agent_safety/weights.json`, `test_strings.json`, `policy.json`. Poisoned string scores +14027 (injection), rent string −144211 (benign) |
| 2.1 API + SQLite skeleton + fake worker | Done | `control/main.py`, `control/db.py` (tables `job`, `task`, `worker`, `event`), `control/fake_worker.py` |
| 2.2 Splitter + join tree | Done | A 4-segment job ran 9 tasks (1 execute, 4 prove, 3 join, 1 finalize). Joins start as soon as two neighbouring receipts exist. `pytest` checks the tree for N = 1..64 |
| 2.3 `place()` with 3 modes + logged reasons | Done | 12 unit tests pass (never downgrades). Live run: high → private, medium → confidential, low → public, each with its reason in `event` |
| 2.4 Leases, heartbeats, retries | Done, partly re-verified | A worker killed mid-prove had its task requeued (`requeued prove … (attempt 2)`). See "What's left" |
| 2.5 Per-job AES-256-GCM keys | Done | After a high job: 0 task rows in SQLite contain a key, `KEYS jobkey:*` is empty, and storage keeps only `receipt.bin` and `journal.bin` |
| 2.6 Metering + `vc` CLI | Done | `vc cost` on the high job: 53.2 s proof time, 29.2 worker-seconds, USD 0.00137 / PKR 0.38, split by pool and by task kind |
| Handoff doc | Done | `docs/control-plane.md` (endpoints, Redis keys, object keys, contracts) |
| Model numbers for the report | Done | `docs/models.md` |

### Changes from the guide and the plan (please note)

| Change | Why |
| --- | --- |
| **SeaweedFS** replaces MinIO (S3 API on port 8333, file browser on 8888) | MinIO's official image was removed from Docker Hub. The code is plain boto3 S3, so a GCS bucket can still replace it |
| Bucket is **`vc-jobs`**, not `vc` | S3 bucket names need 3+ characters; SeaweedFS rejects `vc` |
| API runs on **port 8001** on the dev laptop | Port 8000 is used by another project there. Set `api_url` accordingly |
| Safety classifier hashes with **FNV-1a 32**, not sklearn's `HashingVectorizer` | This was the plan's own fallback, adopted up front so Rust and Python can never disagree |
| The execute task now carries **`segment_po2`** | The plan's contract 2 had no way to tell the worker the segment size. The field is extra, so nothing else changes |
| Keys are never stored in SQLite; Redis runs with persistence off | So the per-job key exists only in memory and in the Redis message |

---

## 2. What is left

### Part 2 (my side)

- [ ] **E3 dry run** (`bench/e3_dry.py`). The script is written but has not been run yet. It takes about 25 min on fake workers. Expected `secrets_seen_by_untrusted`: 5 / 0 / 0 for all_public / all_private / hybrid.
- [ ] **Clean rerun of the Spot-preemption test** (Step 8). Last time, an old worker with the same id was still running, so the requeue came from the *lease timeout* instead of *heartbeat expiry*, and the requeued task was not seen finishing. Rerun with only two fresh public workers.
- [ ] **Put the code in the team repo.** The folder is not a git repository yet. Add `control/vc.db`, `control/train/data/` and `.venv/` to `.gitignore`.
- [ ] Check the deepset/prompt-injections licence before anything is published.
- [ ] Real E3 run on the real pools (→ `bench/results/e3.csv`), with Part 3.
- [ ] Report chapters: architecture, scheduler, results (Day 7).

### Known limits to state in the report

- A worker killed between popping a task and its first busy heartbeat leaves that task queued forever. The real worker closes this gap by heartbeating *before* it pops (see 3.2).
- The control plane does not check `program` against `programs.json`. An unknown program fails on the worker and is retried 3 times.
- No auth on the API or Redis. They are reachable only over Tailscale.

---

## 3. Instructions for Talha: integrating Part 1 with the control plane

### 3.1 Run my stack locally (about 5 minutes)

From the `verifiable-cloud/` folder, with Python 3.11+ and Docker:

```bash
python -m venv .venv && .venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install fastapi "uvicorn[standard]" sqlmodel redis boto3 cryptography httpx pyyaml pytest
docker compose -f control/dev-compose.yml up -d           # Redis :6379, SeaweedFS S3 :8333, browser :8888
uvicorn control.main:app --host 0.0.0.0 --port 8001       # Swagger: http://localhost:8001/docs
pytest control/tests                                      # 13 tests
```

If port 8000 is free on your machine you can use it, but then change `api_url` in `control/config.yaml`.

Smoke test with fake workers (each in its own terminal):

```bash
python -m control.fake_worker --pool public --id pub-1 --segments 4
python -m control.cli submit --program hash_loop --input control/config.yaml --sensitivity low --wait
```

The fake worker in `control/fake_worker.py` is the **reference implementation** of everything your Rust worker must do. Only its "proofs" are fake (SHA-256). Read it first: it is about 80 lines.

S3 login: endpoint `http://<host>:8333`, access key `vcadmin`, secret `vcadmin-secret`, region `us-east-1`, bucket `vc-jobs`, path-style addressing.

### 3.2 What `vc-worker --pool <name>` must do

**Loop**

1. Set the heartbeat `worker:<id>` = `{"worker_id","pool","state":"idle","task_id":null}` with `EX 15`, and refresh it every 5 s.
2. `BLPOP q:<pool>` (only your own pool). **As soon as you pop a task**, set the heartbeat to `state: "busy", task_id: <id>`. Better still, mark yourself busy *before* the pop, to close the known gap in section 2.
3. Run the task, then `POST {api_url}/tasks/{task_id}/done` (contract 3) with `status: "ok"` or `"error"` plus an `error` string. Errors are retried up to 3 times, so never swallow them.
4. Go back to idle. On SIGTERM, finish the current task, report it, and exit.

**Task kinds.** All object keys come in the message; never build them yourself, **except the segment keys**:

| kind | Read | Do | Write | Report |
| --- | --- | --- | --- | --- |
| execute | `input_key` (decrypt if `enc_key_b64` is present) | Run the guest with the executor, segment size `2^segment_po2` | Segments to **`jobs/<job_id>/seg/<i>.bin`** for i = 0..N-1 (encrypted if a key is present); the journal (plain) to `output_key` | `segments: N`, `cycles` (**required**) |
| prove | `segment_key` (decrypt if needed) | `prove_segment` + `lift` | Succinct receipt to `output_key` | — |
| join | `left_key`, `right_key` (left covers the lower segments) | `join(left, right)` | Joined receipt to `output_key` | — |
| finalize | Root receipt from `left_key`, journal from `input_key` | Wrap into a full `Receipt`, `verify(image_id)` | Final receipt to `output_key` | — |

**Encryption format** (when `enc_key_b64` is present, i.e. high and medium jobs): base64-decode the key to get 32 bytes for AES-256-GCM. A blob is `12-byte random nonce || ciphertext || 16-byte tag`, with no associated data. In Rust, the `aes-gcm` crate's `Aes256Gcm::encrypt(nonce, plaintext)` returns exactly `ciphertext||tag`, so prepend the nonce. The input and the segments are encrypted; receipts and the journal are not. Never log or persist the key.

**Idempotency:** a task may run twice after a requeue. Overwrite outputs; the control plane ignores the second result.

### 3.3 Guest inputs from Part 2

**Fraud guest** (`guests/fraud/weights.json`)

- Features: V1..V28, Amount (29 values). Each feature is `x_i = round(x * 2^16)` as i64 (already done in `test_transactions.json`).
- `fraud = (Σ weights[i] * x_i) + bias_s2 >= 0`. Use i128, or check that the i64 range is enough for your batch (the products are about 2^32 scale).
- Acceptance: on `test_transactions.json`, your verdict must equal the `fixed` field on all 498 rows.

**Safety guest** (`guests/agent_safety/weights.json`, `policy.json`)

- Tokenizer: lowercase, split on any char not in `a-z`, drop empty tokens.
- Hash: FNV-1a 32-bit over the UTF-8 bytes (offset `0x811C9DC5`, prime `0x01000193`, wrapping mul), then `% 4096`.
- `score = Σ weights[bucket] over every token (repeats count) + bias_s`; injection if `score >= 0`.
- Acceptance: the `score` values in `test_strings.json` must match exactly (−144211, 14027, 93208, −142997).
- Policy: `allowed_types ["transfer"]`, `max_amount_pkr 20000`, allow-list `ACC-1001 → [ACC-2042, ACC-3003]`. Tell me if you change these and I'll update the file.

### 3.4 What I need from you

1. **`programs.json`** (`name`, ELF path, image ID) for `hash_loop`, `fraud_check`, `agent_safety_check`. These are the `program` names the control plane, the CLI and E3 already use.
2. **The input format for each program**, i.e. the bytes a user passes to `vc submit --input`. For example, is `agent_safety_check` given an `action.json` plus the page text in one file? I'll add sample input files to `bench/` so E3 sends realistic jobs instead of random bytes.
3. **Real numbers** (proof time per segment, peak RAM). I'll put them in `expected_seconds` in `config.yaml`, which sets the lease length: currently prove = 60 s, so the lease is 180 s.

### 3.5 Integration day checklist

- [ ] Workers reach the laptop over Tailscale: set `api_url`, Redis (`redis://<laptop-ts-ip>:6379/0`) and S3 (`http://<laptop-ts-ip>:8333`) in the worker config. Or point my `config.yaml` at the shared stack instead; nothing else changes.
- [ ] Run `vc-worker --pool private` on the laptop next to the API and prove one `hash_loop` low job in dev mode (`RISC0_DEV_MODE=1`), then one high job (encrypted path).
- [ ] Confirm that `GET /jobs/<id>/receipt` → `vc-verify` says valid.
- [ ] Then real proving, then the cloud pools: a confidential VM with `--pool confidential` and the Spot MIG with `--pool public`.
- [ ] Autoscaler: pending public work = `LLEN q:public` + `task` rows with `status='running' AND pool='public'`. Post every resize to `POST /events` with `{"kind":"scaling","message":..., "data":{"pool","queue","old_size","new_size"}}`.
- [ ] Dashboard: read the `job`, `task`, `worker` and `event` tables in `control/vc.db`. The placement reasons are in `event.message` where `kind='placement'`.
- [ ] Check that the hourly rates in `config.yaml` (private 0.169, confidential 0.2027, public Spot 0.035 USD/h) match the machine types actually created.
- [ ] Rerun `bench/e3_dry.py` on the real pools and save the result as `bench/results/e3.csv`.
