# Control plane: interface for the worker pools, autoscaler and dashboard

The control plane is a FastAPI app (`control/main.py`). It accepts jobs, places each one in a pool, splits it into tasks, and tracks those tasks until a receipt exists. Workers talk to it only through Redis, S3 storage and one HTTP callback.

Address: `http://<laptop>:8000`, the port compose, the Windows firewall rule and the VM startup scripts use. Workers get it as `CONTROL_URL` (the laptop's Tailscale address for cloud VMs). Where 8000 is taken, run the API on another port and set `VC_API_URL` for the CLI and bench scripts.

Config: `control/config.yaml`, or the file named by `VC_CONFIG` (compose uses the copy `infra/make_control_config.py` writes). The environment variables `VC_API_URL`, `VC_REDIS_URL`, `VC_S3_ACCESS_KEY` and `VC_S3_SECRET_KEY` override single values.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `POST /jobs` | Submit a job (contract 1): `{program, input_b64, sensitivity: high\|medium\|low, segment_po2=19}` → `{job_id, pool}` |
| `GET /jobs/{id}` | Job row (including `dev_mode`) plus task counts by status |
| `POST /jobs/{id}/cancel` | Optional body `{"reason": "..."}`. Drops the job's queued tasks from Redis, marks the job and its open tasks `cancelled`, erases its key and objects, logs a `cancel` event. A task already running finishes on its worker; its result is ignored and whatever it wrote is deleted. Returns `{job_id, status, removed_from_queue, changed}`; `changed: false` if the job had already ended; 404 if unknown. CLI: `vc cancel <job> [--reason ...]` |
| `GET /jobs/{id}/receipt` | `{receipt_b64, journal_b64}`; returns 409 until the job is done |
| `GET /jobs/{id}/cost` | Proof time, worker-seconds, cost in USD and PKR, split by pool and by task kind, and `dev_mode` |
| `POST /tasks/{id}/done` | Worker result (contract 3), described below |
| `GET /workers` | Live heartbeats |
| `GET /metrics` | Queue lengths and job counts by status |
| `POST /events` | Append an event: `{kind, message, data, ts?}`. `ts` = when it happened (Unix seconds); if missing, `data.decided_at` is used, else the receive time. A `data.ts` field is stored as `data.data_ts` |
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
| execute | `input_key` | `<pool>/jobs/<job>/seg/<i>.bin` for i = 0..N-1, and the journal to `output_key` (= `<pool>/jobs/<job>/journal.bin`) |
| prove | `segment_key` | the receipt to `output_key` |
| join | `left_key`, `right_key` | the joined receipt to `output_key` |
| finalize | the root receipt from `input_key`, the journal from `<pool>/jobs/<job>/journal.bin` (contracts additions 5 and 12) | the final receipt to `output_key` |

## Task result (contract 3), `POST /tasks/{task_id}/done`

```json
{"task_id": "..", "status": "ok|error", "worker_id": "..", "pool": "..", "started_at": 0.0, "ended_at": 0.0,
 "output_key": "..", "segments": 4, "cycles": 2097152, "error": null, "dev_mode": false}
```

`segments` and `cycles` are required for execute. Tasks are idempotent: a result for a task that is already done is ignored.

`dev_mode` (optional, contracts addition 9): `true` when the worker ran with `RISC0_DEV_MODE=1`, so the proof is FAKE. It is stored as `task.dev_mode`; `job.dev_mode` becomes `true` if any task of the job reported `true`, `false` if tasks reported only `false`, and stays `null` if no task said either way. Bench and dashboard code should treat `null` as unknown, not as real.

## Leases and retries

The watchdog checks every 5 s. A running task is requeued when its worker's heartbeat expires, when its worker is alive but its heartbeat no longer names the task (restarted under the same id) for `orphan_grace_s` (20 s), or when it runs past 3x its expected time (execute 10 s, prove 150 s, join 25 s, finalize 5 s; `expected_seconds` in config.yaml). After 3 attempts the job fails: its other open tasks are marked failed and removed from the queue, its key is deleted and its objects are removed. Results that arrive later for a failed or cancelled job are ignored. An `ok` execute result without a usable segment count (a whole number 1..`max_segments`) counts as a failed attempt in the same way (integration issue 19).

## Object keys

Storage is `blob_backend: local` (a folder shared with the worker as its `BLOB_DIR`, key K = file <blob_dir>/K) or `s3` (the compose MinIO at port 9000, bucket `vc-blobs`, credentials from `infra/.env`).

Every key starts with the job's pool (contracts addition 12, integration issue 16): `<pool>/jobs/<job>/input.bin`, `seg/<i>.bin`, `rcpt/<i>.bin` or `rcpt/<lo>-<hi>.bin`, `journal.bin`, `receipt.bin`, e.g. `public/jobs/j_12/seg/3.bin`. A job's tasks all run in `job.pool`, so one prefix per job, and a storage user can be limited to its pool's prefix (`vc-blobs/<pool>/*`). The control plane refuses to build keys from a pool that is not private/confidential/public or a job id that is not a plain name. When a job finishes, only `receipt.bin` and `journal.bin` are kept; cancel and failure delete the whole `<pool>/jobs/<job>/` prefix.

Upgrading: jobs started before this layout keep their old `jobs/<job>/...` keys and are not understood by a worker that builds `<pool>/...` keys. Let running jobs finish (or cancel them) before switching the control plane and the workers together. Finished jobs are fine: their receipt and journal keys are stored in the `job` row.

## For the autoscaler

- Pending public work = `LLEN q:public` + the rows in the `task` table with `status = 'running'` and `pool = 'public'`.
- Post every resize to `POST /events` with `{"kind": "scaling", "message": "...", "data": {"pool": .., "queue": .., "old_size": .., "new_size": ..}}`.
- Workers should finish their current task on SIGTERM. On Spot preemption, the lease watchdog requeues the task within about 20 s.

## For the dashboard

SQLite database `control/vc.db` (compose: `infra/.run/control-data/vc.db`), with tables `job`, `task`, `worker` and `event`. Job and task status: `queued`, `running`, `done`, `failed`, `cancelled`. Event kinds are `placement` (the message includes the reason), `task`, `lease`, `job`, `cancel` and `scaling`. `job.dev_mode` / `task.dev_mode` mark fake proofs (see contract 3). Columns added in later versions are added to an existing `vc.db` automatically when the API starts.

## Placement rules

| Sensitivity | Default pool | Allowed overflow | Never |
| --- | --- | --- | --- |
| high | private | none | confidential, public |
| medium | confidential | private, if confidential is saturated and private has an idle worker | public |
| low | public | confidential, then private, if the public queue has 20 or more tasks and that pool has an idle worker | none |

A job is placed once, when it is submitted, and all of its tasks stay in that pool.

Demo console: `GET /ui/` (plain HTML/JS in `control/ui/`) over read-only `/api/*` endpoints in `control/ui_api.py` (overview, jobs, task graph, events, economics) and `POST /api/demo/submit`, which builds guest inputs (`control/demo_inputs.py`, same bytes as `bench/make_inputs.py`). Run sheet: `docs/part2-demo.md`.

Console from another origin (e.g. a Vercel link): open the page with `?api=<control API address>`, e.g. `https://<console>/?api=https://xyz.trycloudflare.com` (a trailing slash is removed); every console call then goes to that address, and the page header shows which API it is talking to. Without the parameter it calls its own server, as at `localhost:8000/ui/`. The browser only allows those calls if the control API lists the page's origin in `VC_CORS_ORIGINS`: comma-separated origins, exact scheme + host + port, no path (e.g. `VC_CORS_ORIGINS=https://vc-console.vercel.app,http://localhost:5500`). Empty or unset (the default): no CORS middleware at all, so behaviour is unchanged. Compose passes it to `control-api` from `infra/.env` (empty by default). The verifier links go to the Streamlit dashboard on port 8501 of the page's own host, or to `?dash=<dashboard address>` if given.

CORS does not stop anyone calling the API directly, so requests through a public tunnel are locked (`control/public_guard.py`). A request is treated as coming through a tunnel if it carries a proxy header (`Cf-Connecting-Ip`, `Cf-Ray`, `X-Forwarded-For` or `Forwarded`), which the laptop, the compose services and the Tailscale workers never send. Such a request may load `/` and `/ui/...`, and call only the console's routes (`GET /api/*`, `POST /api/demo/submit|bank`, `GET /jobs/{id}/receipt`, `POST /jobs/{id}/cancel`, `POST /admin/mode/{mode}`), with the header `x-vc-token` equal to `VC_PUBLIC_TOKEN` (401 otherwise). Every other route is refused through a tunnel (403), and with `VC_PUBLIC_TOKEN` empty or unset all of the console's routes are refused too. The console sends the token it was opened with (`?token=`, kept in the tab's sessionStorage and removed from the address bar). Direct requests are not checked. Steps: `docs/part2-demo.md`, "Public link".
