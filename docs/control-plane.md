# Control plane: interface for the worker pools, autoscaler and dashboard

The control plane is a FastAPI app (`control/main.py`). It accepts jobs, places each one in a pool, splits it into tasks, and tracks those tasks until a receipt exists. Workers talk to it only through Redis, S3 storage and one HTTP callback.

Local dev address: `http://<laptop>:8001` (port 8000 is taken on the dev laptop). On integration day, set `api_url` in `control/config.yaml` to the laptop's Tailscale address on every worker.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `POST /jobs` | Submit a job (contract 1): `{program, input_b64, sensitivity: high\|medium\|low, segment_po2=19}` → `{job_id, pool}` |
| `GET /jobs/{id}` | Job row plus task counts by status |
| `GET /jobs/{id}/receipt` | `{receipt_b64, journal_b64}`; returns 409 until the job is done |
| `GET /jobs/{id}/cost` | Proof time, worker-seconds, cost in USD and PKR, split by pool and by task kind |
| `POST /tasks/{id}/done` | Worker result (contract 3), described below |
| `GET /workers` | Live heartbeats |
| `GET /metrics` | Queue lengths and job counts by status |
| `POST /events` | Append an event: `{kind, message, data}` |
| `POST /admin/mode/{mode}` | `hybrid` \| `all_public` \| `all_private` (used by experiment E3) |

## Redis keys

- `q:private`, `q:confidential`, `q:public`: lists of task messages (contract 2). Workers `BLPOP` only their own pool's list.
- `worker:<id>`: heartbeat (contract 4), `{worker_id, pool, state: idle|busy, task_id}`, refreshed every 5 s with a 15 s expiry. Send a busy heartbeat as soon as you take a task.
- `jobkey:*`: **internal; nobody else may read these.** Per-job AES-256-GCM keys, deleted when the job ends.

## Task message (contract 2)

```json
{"task_id": "t_..", "job_id": "j_..", "kind": "execute|prove|join|finalize", "pool": "public",
 "program": "fraud_check", "input_key": "..", "segment_key": "..", "left_key": "..", "right_key": "..",
 "output_key": "..", "segment_po2": 19, "enc_key_b64": "<only for high and medium jobs>"}
```

`segment_po2` is sent only on execute tasks (segment size = 2^segment_po2 cycles). When `enc_key_b64` is present, the input and every segment are encrypted as `12-byte nonce || AES-GCM ciphertext+tag`. Receipts and the journal are not encrypted.

| kind | reads | writes |
| --- | --- | --- |
| execute | `input_key` | `jobs/<job>/seg/<i>.bin` for i = 0..N-1, and the journal to `output_key` |
| prove | `segment_key` | the receipt to `output_key` |
| join | `left_key`, `right_key` | the joined receipt to `output_key` |
| finalize | the root receipt from `input_key`, the journal from `jobs/<job>/journal.bin` (contracts addition 5) | the final receipt to `output_key` |

## Task result (contract 3), `POST /tasks/{task_id}/done`

```json
{"task_id": "..", "status": "ok|error", "worker_id": "..", "pool": "..", "started_at": 0.0, "ended_at": 0.0,
 "output_key": "..", "segments": 4, "cycles": 2097152, "error": null}
```

`segments` and `cycles` are required for execute. Tasks are idempotent: a result for a task that is already done is ignored.

## Leases and retries

A running task is requeued when its worker's heartbeat expires or when it runs past 3x its expected time (execute 10 s, prove 150 s, join 25 s, finalize 5 s; `expected_seconds` in config.yaml). After 3 attempts the job fails, its key is deleted and its objects are removed.

## Object keys (bucket `vc-jobs`)

Storage is `blob_backend: local` (a folder shared with the worker as its `BLOB_DIR`, key K = file <blob_dir>/K) or `s3` (bucket `vc-jobs`). Keys: `jobs/<job>/input.bin`, `seg/<i>.bin`, `rcpt/<i>.bin` or `rcpt/<lo>-<hi>.bin`, `journal.bin`, `receipt.bin`. When a job finishes, only `receipt.bin` and `journal.bin` are kept.

## For the autoscaler

- Pending public work = `LLEN q:public` + the rows in the `task` table with `status = 'running'` and `pool = 'public'`.
- Post every resize to `POST /events` with `{"kind": "scaling", "message": "...", "data": {"pool": .., "queue": .., "old_size": .., "new_size": ..}}`.
- Workers should finish their current task on SIGTERM. On Spot preemption, the lease watchdog requeues the task within about 20 s.

## For the dashboard

SQLite database `control/vc.db`, with tables `job`, `task`, `worker` and `event`. Event kinds are `placement` (the message includes the reason), `task`, `lease`, `job` and `scaling`.

## Placement rules

| Sensitivity | Default pool | Allowed overflow | Never |
| --- | --- | --- | --- |
| high | private | none | confidential, public |
| medium | confidential | private, if confidential is saturated and private has an idle worker | public |
| low | public | confidential, then private, if the public queue has 20 or more tasks and that pool has an idle worker | none |

A job is placed once, when it is submitted, and all of its tasks stay in that pool.
