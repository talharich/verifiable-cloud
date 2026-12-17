# vc-worker

The worker for the verifiable-cloud proof engine. It takes tasks from Redis, runs one step of a
RISC Zero proof (execute, prove, join or finalize), stores the output in blob storage, and reports
to the control plane. Contracts: `docs/contracts.md` (sections 2, 3 and 4, plus additions 5 to 7).

Pinned versions: risc0-zkvm **3.1.0** (cargo-risczero / r0vm 3.1.0). The worker proves **in-process**
(risc0-zkvm feature `prove`); it does not need the `r0vm` binary at runtime.

## Build and run

```bash
cd worker
cargo build --release --bins          # vc-worker, vc-verify, vc-crypt, vc-blob, vc-imageid, split_prove_merge
./scripts/make_programs_json.sh       # builds every guest, writes guests/programs.json

CONTROL_URL=http://127.0.0.1:8000 ./target/release/vc-worker --pool private --id priv-vm-1
```

`--pool <name>` (required) chooses the queue `q:<name>`. `--id` sets the worker id (else `WORKER_ID`,
else `<pool>-<hostname>-<pid>`). Stop it with **SIGTERM** (or Ctrl-C). It finishes the task it is
running, reports it, deletes its heartbeat key and exits 0. A task in progress is never cut off,
so a real `prove` can take minutes to stop.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `CONTROL_URL` | **required** | Base URL of the control plane. Results go to `POST $CONTROL_URL/tasks/{task_id}/done`. |
| `REDIS_URL` | `redis://127.0.0.1:6379/` | Redis holding the task queues and heartbeats. |
| `BLOB_BACKEND` | `local` | `local` = folder `BLOB_DIR`; `s3` = S3/MinIO bucket (see "Blob storage"). Anything else is an error. |
| `BLOB_DIR` | `worker/.blobs` | Root folder of the local blob store (`BLOB_BACKEND=local`). |
| `S3_ENDPOINT` | required for `s3` | e.g. `http://100.x.y.z:9000` (MinIO). Path-style URLs: `<endpoint>/<bucket>/<key>`. |
| `S3_BUCKET` | required for `s3` | Bucket holding every blob, e.g. `vc-blobs`. It must exist; the worker does not create it. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | required for `s3` | S3 credentials (for MinIO: the root user/password or an access key). |
| `S3_REGION` | `us-east-1` | Region used for request signing (MinIO accepts us-east-1). |
| `AWS_SESSION_TOKEN` | unset | Optional, for temporary credentials (e.g. STS AssumeRole). |
| `PROGRAMS_JSON` | `guests/programs.json` | Program registry: name, ELF path, image ID. |
| `WORKER_ID` | `<pool>-<hostname>-<pid>` | Worker id, used when `--id` is not given. |
| `RISC0_DEV_MODE` | unset | `1` = dev mode. Every step runs, but receipts are **fake** and the final receipt only verifies for a verifier that also has dev mode on. Never set it in production. |
| `RUST_LOG` | unset | risc0 tracing, e.g. `RUST_LOG=info`. |

## Redis keys

| Key | Type | Who writes | Meaning |
|---|---|---|---|
| `q:<pool>` | list | control plane `RPUSH`, worker `BLMOVE` (2 s timeout) | Task messages (contract 2), one JSON string per item. |
| `processing:<id>` | list | worker | The message the worker is working on: `BLMOVE q:<pool> processing:<id> LEFT RIGHT` takes it atomically, `LREM` removes it after the result is reported. At startup the worker moves anything left there (by an earlier run with the same id that was killed) back to the head of `q:<pool>`. A control plane can also requeue `processing:<id>` of a worker whose heartbeat expired (not done yet). |
| `worker:<id>` | string | worker, `SET ... EX 15` every 5 s | Heartbeat (contract 4): `{"worker_id","pool","state":"idle"|"busy","task_id"}`. Deleted on clean shutdown; otherwise it expires 15 s after the worker dies. Written **at once** when a task is taken (busy + task_id) and when it ends (idle), besides the 5 s tick. |

The worker never touches any other key. A message that is not valid JSON is logged and dropped.

**Every Redis command vc-worker sends** (integration issue 17; checked against the per-pool ACL users of
`infra/redis/start.sh` on part3-infra):

| Command | Key(s) | When |
|---|---|---|
| `AUTH <user> <pass>` (+ `CLIENT SETINFO` x2, errors ignored; `SELECT` only if the URL's db is not 0) | none | each connection (redis-rs 0.27 handshake), 2 connections |
| `LMOVE processing:<id> q:<pool> RIGHT LEFT` | `processing:<id>`, `q:<pool>` | startup, until the list is empty; **before** the first heartbeat |
| `BLMOVE q:<pool> processing:<id> LEFT RIGHT 2` | `q:<pool>`, `processing:<id>` | taking a task |
| `SET worker:<id> <json> EX 15` | `worker:<id>` | heartbeat: every 5 s, at once on take (busy) and after the result (idle) |
| `LREM processing:<id> 1 <msg>` | `processing:<id>` | after the result is reported |
| `DEL worker:<id>` | `worker:<id>` | clean shutdown |

With per-pool ACL users the worker's Redis user must be allowed `~q:<pool> ~processing:<id> ~worker:<id>` and
the commands above. So `--pool` must be that user's pool and `--id` must start with the pool's id prefix
(Part 3: `private-`, `vc-conf-`, `vc-public-`; the default id `<pool>-<host>-<pid>` matches only `private-`).
A worker whose user may not use these keys stops at the startup `LMOVE` with a NOPERM error, exit 1, without
writing a heartbeat. `tests/e2e.sh` can run against such a Redis: `ADMIN_REDIS_URL` (the script's own
control-plane connection, default user), `REDIS_URL` (the worker's user) and `E2E_WORKER_ID`.
If it at least contains a `task_id`, an `error` result is reported for it.

## Tasks (contract 2) and what each one does

| kind | Reads | Writes | Result extras |
|---|---|---|---|
| `execute` | `input_key` (decrypted if `enc_key_b64`) | `<pool>/jobs/<job_id>/seg/<i>.bin` for every segment (encrypted if key), `<pool>/jobs/<job_id>/journal.bin` (plaintext) | `segments`, `cycles` (= total cycles); `output_key` = task's `output_key` or `<pool>/jobs/<job_id>/seg/` |
| `prove` | `segment_key` (decrypted if key); for the last segment also `<pool>/jobs/<job_id>/journal.bin` | `output_key`: lifted **succinct** receipt | none |
| `join` | `left_key`, `right_key` (succinct receipts, **left = earlier segments**) | `output_key`: joined succinct receipt | none |
| `finalize` | `input_key` = root (fully joined) receipt, `<pool>/jobs/<job_id>/journal.bin` | `output_key`: full `Receipt`, **verified against the program's image ID** before saving | none |

- `segment_po2` (optional, execute only): chunk size as a power of two, **default 19** (contracts
  addition 6). A real prove at 19 peaks at about 4.7 GB; at 20 it ran out of memory on the 7.6 GB laptop.
- Joins must be over **consecutive** ranges, left before right: (0+1), (2+3), then (0-1 + 2-3).
  An odd one out is carried up a level unchanged. Key naming used by the e2e test: leaves
  `<pool>/jobs/J/rcpt/<i>.bin`, joined ranges `<pool>/jobs/J/rcpt/<a>-<b>.bin`.
- A task in a pool other than `public` **must** carry `enc_key_b64` for execute/prove; otherwise it
  fails with an error and nothing is written in plaintext.
- `program` must be a name in `programs.json`. The worker checks that the ELF still hashes to the
  listed image ID, and refuses to run if programs.json is stale.

**Running a task twice is safe** (contracts addition 13, integration issue 18): before doing the work, prove,
join and finalize check their `output_key`; if it already exists and is valid (seal verifies and the claim is
the one this task would prove: same segment pre/post state, or left joined with right; finalize: journal
matches and the receipt verifies against the image ID), the work is skipped and the result carries
`"skipped_existing": true` (checked in a few ms). A corrupt or wrong output is redone and overwritten. Dev mode
accepts only its own fake receipts. Test: `tests/idempotent.sh dev|real [loops] [po2] [pool]`.

Result (contract 3): `status` is `"ok"` or `"error"` (with `error` text); `started_at`/`ended_at`
are Unix seconds (float). The report is retried 3 times. If all attempts fail, the worker logs
`GAVE UP` and moves on, so the control plane should treat a task with no result as failed after a
timeout.

## Blob storage

Keys are `/`-separated paths that **start with the pool**: `<pool>/jobs/<job_id>/...`, e.g.
`public/jobs/j_12/seg/3.bin` (contracts addition 12, integration issue 16), so a storage user can be limited
to one pool's prefix. The worker builds only the segment and journal keys itself, from the task's `pool`
and `job_id` (a task whose pool or job_id is not a plain `[A-Za-z0-9_-]+` name is refused before any I/O);
every other key comes from the task message and is used as given. Two backends with the **same key layout**
(`src/blob.rs`, chosen by `BLOB_BACKEND`):

- `local` (default): key `K` is the file `$BLOB_DIR/K`. Writes go to a temp file and are then renamed,
  so a reader never sees half a blob.
- `s3`: key `K` is the object `K` in bucket `$S3_BUCKET` at `$S3_ENDPOINT`, path-style
  (`<endpoint>/<bucket>/public/jobs/j_12/seg/3.bin`), so MinIO and SeaweedFS work. Client: `rust-s3`
  0.39, blocking (no async runtime). An S3 PUT is atomic, so readers never see half a blob either.
  Any non-2xx answer (missing key, wrong credentials) fails the task with the S3 error text.

Keys with `..`, a leading `/`, `\` or empty parts are rejected by both backends before any I/O.
Tested against a real MinIO (`RELEASE.2026-12-10T19-06-49Z`, the same build as the infra compose):
unit test `s3_roundtrip_if_configured` and `tests/e2e.sh` with `BLOB_BACKEND=s3` (see "Tests").

Blob formats (all bincode 1.3 of risc0-zkvm 3.1.0 types):

| Blob | Content |
|---|---|
| `input.bin` | raw guest input bytes, passed with `ExecutorEnvBuilder::write_slice` (for hash_loop: `u32` loops, little-endian) |
| `seg/<i>.bin` | `risc0_zkvm::Segment` |
| `rcpt/*.bin` | `SuccinctReceipt<ReceiptClaim>` |
| `journal.bin` | raw journal bytes (risc0 serde words) |
| final receipt | `risc0_zkvm::Receipt` (inner = Succinct; Fake in dev mode) |

## Encryption format

The same format is used everywhere (contract addition 7): job inputs and segments of **high/medium**
jobs, i.e. whenever the task has `enc_key_b64`.

```
blob = nonce (12 random bytes) || AES-256-GCM(key, nonce, plaintext)   # ciphertext followed by the 16-byte tag
key  = base64-decode(enc_key_b64), exactly 32 bytes;  no associated data
```

A wrong key or any changed byte makes decryption fail, and the task reports an error. Receipts and
the journal are not encrypted: they are proofs and public output. Tool: `vc-crypt enc|dec <key_b64> <in> <out>`.

## Other tools

- `vc-verify <receipt> --program <name> [--programs file] [--json]`: prints `VALID`/`INVALID` and
  the decoded output (hash_loop, agent_safety_check and fraud_check are known; others show journal hex). The
  safety journal is decoded as action_hash, model_hash, policy_hash, policy_version, verdict
  (contracts addition 8). Exit
  0 = valid, 1 = invalid, 2 = usage error. `--json` gives one JSON line (used by DemoBank).
- `vc-blob get|put <key> <file>`: copy one blob between a file and the store the worker would use
  (same env: `BLOB_BACKEND`, `BLOB_DIR` / `S3_*`). The e2e test does all its blob I/O with it.
- `vc-imageid <elf>`: image ID of a guest ELF.
- `split_prove_merge <elf> <loops> [po2]`: the single-machine split, prove, lift, join, verify
  test (Task 2). Writes step timings to `split_merge_steps.csv` in `bench/results/` (real proofs) or
  `worker/results/dev/` (dev mode).

## Tests

Where results go (integration issue 15): `bench/results/` holds **real proofs only**. Every tool here picks
the folder from its mode: real runs write `bench/results/` (CSV) and `bench/results/logs/`, dev-mode runs
(fake receipts) write the same file names under `worker/results/dev/` and `worker/results/dev/logs/`.

```bash
cargo test --release                       # blob store + AES-GCM unit tests
tests/e2e.sh dev 400 19 private           # full job through Redis + mock control plane, dev mode
tests/e2e.sh dev 400 default private      # same, segment_po2 left out: expect 4 segments (default 19)
nohup tests/e2e.sh real 400 19 private > ../bench/results/logs/e2e_real.log 2>&1 &   # real proofs

# Another program: give its raw input and a string the decoded output must contain.
(cd .. && python3 bench/make_inputs.py)   # honest demo action + policy.json + weights.json
PROGRAM=agent_safety_check INPUT_FILE=../bench/inputs/agent_safety_check.bin EXPECT='"approve":true' tests/e2e.sh real 0 default private
# PROGRAMS_JSON=../guests/programs.local.json if your local build's image IDs differ from the committed file
```

Same job against S3/MinIO (every blob, the e2e script's own input upload and receipt download
included, goes through the S3 backend):

```bash
cargo test --release --lib     # with S3_TEST_ENDPOINT, S3_TEST_BUCKET, AWS_* set, also a real put/get round trip
BLOB_BACKEND=s3 S3_ENDPOINT=http://127.0.0.1:9000 S3_BUCKET=vc-blobs \
  AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... tests/e2e.sh dev 400 19 private
```

`tests/mock_control.py` is the mock control plane. It logs every `POST /tasks/{id}/done` to a JSONL
file. The e2e test checks every task result, `vc-verify` on the final receipt, that segments at
rest are encrypted, the heartbeat, and a clean SIGTERM shutdown.
