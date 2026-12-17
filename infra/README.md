# infra/: Part 3 (cloud, scaling, ops)

Three worker pools, one Redis queue each (`q:private`, `q:confidential`, `q:public`):

| Pool | Where | Brought up by | Scaled by |
|---|---|---|---|
| private (high) | laptop, Docker containers | `docker compose` (`infra/docker-compose.yml`) | fixed: `docker compose up -d --scale worker=N` |
| confidential (medium) | `vc-conf-1..N`: `c2d-standard-4` AMD SEV Confidential VMs, asia-south1-a | `gcp/confidential_pool.sh` | autoscaler: start / stop |
| public (low) | MIG `vc-public`: 0 to 6 `e2-standard-4` Spot VMs | `gcp/public_pool.sh` | autoscaler: MIG resize |

Cloud VMs join the tailnet (Tailscale, ephemeral key) and reach the laptop's Redis/MinIO/API at
`LAPTOP_TS_IP`. Only the laptop runs the control plane, the autoscaler and the dashboard.

**Stub vs real.** `stub-worker/` is a plumbing-test worker that proves nothing (ids start with
`stub-`). Its timings never go into `bench/results/` or graphs. The real worker is Part 1's
`worker/Dockerfile` image. Switch by changing `WORKER_IMAGE` in `infra/.env`.

## Setup order

1. **Secrets file.** `cp infra/.env.example infra/.env`, then fill in `infra/.env` (gitignored):
   `LAPTOP_TS_IP` (`tailscale.exe ip -4`), `TS_AUTHKEY` (reusable + ephemeral key from the Tailscale
   admin console), `REDIS_PASSWORD` (letters and digits only), `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`
   (8+ characters), `GHCR_USER`, `WORKER_IMAGE` (replace `<user>`).
2. **Docker.** Docker Desktop running, with Settings → Resources → WSL integration → Ubuntu on,
   so `docker` works inside WSL.
3. **Python.** Scripts use the repo venv: `.venv/bin/python` (needs redis, httpx, streamlit, pandas,
   altair, matplotlib: `.venv/bin/pip install -r infra/requirements.txt`).
4. **Image.** `infra/push_image.sh` builds the stub and pushes it to GHCR. VMs pull it with no login
   if the package is public; otherwise set `GHCR_READ_TOKEN` (read:packages) in `infra/.env`.
5. **Local test** (free), then **cloud** (billable; see costs below).

## Commands

| Command | What it does | Costs money? |
|---|---|---|
| `cd infra && docker compose up -d --wait` | Redis, MinIO (+ bucket), private workers | no |
| `cd infra && docker compose up -d --scale worker=4` | resize the private pool | no |
| `cd infra && docker compose ps` | health of each service (`healthy` / `exited (0)` for minio-init is good) | no |
| `infra/push_image.sh` | build + push the stub image | no |
| `infra/build_worker.sh` | build the REAL vc-worker once (tag = git sha, cargo jobs capped at 2 for a 10 GB laptop), detached, live status; `--status` to watch again. Everyone then pulls that one image | no |
| `infra/gcp/public_pool.sh up` | new instance template + MIG `vc-public` at size 0 | no (no VMs yet) |
| `infra/gcp/public_pool.sh resize N` | run N Spot VMs (asks first, shows an hourly estimate) | **yes** |
| `infra/gcp/public_pool.sh status` / `down` | show / delete MIG + templates | no |
| `infra/gcp/confidential_pool.sh up` | create `vc-conf-1..N` (asks first) | **yes** |
| `infra/gcp/confidential_pool.sh start` / `stop` / `down` / `status` | | start: **yes** |
| `infra/up.sh` | all of the above in order + the autoscaler in the background | **yes** (confidential VM until it is stopped) |
| `infra/teardown.sh [--local]` | delete MIG, templates, every `vc-*` VM; list what's left | no |
| `.venv/bin/python infra/measure_boot.py` | one VM 0 → 1 → 0, time to first heartbeat | **yes** (a few minutes) |
| `infra/autoscaler/run.sh start [--dry-run]` / `stop` / `status` | the one way to run the autoscaler in the background (up.sh and teardown.sh use it); it writes its own pid to `infra/.run/autoscaler.pid`; log `infra/.run/autoscaler.log` (or `$AUTOSCALER_LOG`) | live: **yes** (it scales VMs); `--dry-run`: no |
| `.venv/bin/python infra/autoscaler/autoscaler.py --dry-run` | decide + log only, no gcloud, in the foreground | no |
| `.venv/bin/python infra/autoscaler/push_dummy_tasks.py --pool public --count 12` | DUMMY tasks for plumbing tests | no |
| `.venv/bin/python infra/autoscaler/push_dummy.py --pool public --count 20` | STUB tasks (`stub-` ids) for live stub tests; logs the push time to `infra/.run/live_push.log` | no |
| `.venv/bin/python infra/autoscaler/record_live.py [--out CSV]` / `--status` | row every 2 s (queues, VMs, workers, vCPUs, last decision) + per-task transitions; `--status` = one-line live view | no |
| `.venv/bin/python infra/autoscaler/plot_live.py` | chart from that CSV only | no |
| `infra/env_swap.sh stub [SECONDS]` / `restore` / `show` | point `infra/.env` at the stub image for one run, then put it back | no |
| `infra/kill_switch.sh arm MINUTES` / `disarm` / `status` | detached: after MINUTES runs teardown.sh on its own (teardown.sh disarms it) | no (it deletes) |
| `infra/gcp/serial_watch.sh VM OUT` | keeps a masked copy of a VM's vc-startup / vc-worker / vc-shutdown serial lines | no |
| `.venv/bin/python -m unittest infra/autoscaler/test_autoscaler.py` | autoscaler decision tests | no |
| `.venv/bin/streamlit run dashboard/app.py` | dashboard at http://localhost:8501 (Windows browser) | no |

Hourly cost estimates (Google's Cloud Billing Catalog, asia-south1, prices effective 2026-12-11; estimates, not results):
- public Spot `e2-standard-4`: $0.0966 machine + $0.0025 external IP + $0.0033 for the 20 GB disk ≈ **$0.10 per VM**
  (6 VMs ≈ $0.61/hour). Spot prices can change up to once a day.
- confidential `c2d-standard-4`: $0.1199 machine + at least $0.022 SEV extra (4 × $0.005479 per vCPU, from
  Google's Confidential VM pricing page; its per-GB part is not confirmed) + $0.005 IP + $0.0033 disk
  ≈ **$0.15 per VM** while running. Stopped: only the disk (≈ $0.0033/hour).
Free-trial limit: 32 vCPUs in
all; the autoscaler keeps public + confidential ≤ 28 vCPUs (6 × 4 + 1 × 4 = 28 exactly).

## What the outputs mean

**`docker compose ps`**: one line per container. *State* `running` = up; *Health* `healthy` = it
answers its own check (Redis replies to ping, MinIO is ready). `minio-init` should show `exited (0)`:
it creates the bucket once and stops.

**Autoscaler log** (`infra/.run/autoscaler.log`, or the terminal with `--dry-run`):
- `tick` line every 10 s: *queues*: tasks waiting in each pool's queue; *workers alive*: workers
  whose heartbeat is fresh (seen in the last 15 s); *size*: VMs asked for (public = the group's
  target size, confidential = VMs started). `(simulated)` = dry-run, nothing real changed.
- decision lines, also stored as events: `scale` = size changed (old → new and why), `hold` = load
  dropped and the 60 s wait before shrinking started (or was cancelled), or a shrink was held back because
  the VMs are busy / tasks are still queued, `cap` = held back by the 28-vCPU limit, `error` = a gcloud
  call failed (the loop keeps going). A shrink names the VMs it removed ("removed idle by name: ...");
  it never removes a VM whose worker is busy.

**`measure_boot.py`**: the bar fills with elapsed time vs the 15-minute timeout; the text shows the
VM's state (`PROVISIONING`, `STAGING`, `RUNNING`) then "waiting for its worker heartbeat".
*seconds_to_ready* = from asking for the VM until its worker first reports in: VM boot + installing
Docker and Tailscale + pulling the image + worker start. Real-image rows go to
`bench/results/boot_time.csv`; stub rows to `infra/results/boot_time_stub.csv` (not a result).

**`teardown.sh`**: the last block lists every kind of billable resource still in the project.
Every list empty = nothing left that costs money.

**Dashboard**: three pool tiles (workers alive, how many busy, tasks queued); the elasticity chart
(per pool: workers, VMs requested (dashed), queue depth over the last 30 min); jobs, placement log,
autoscaler decisions, session cost, DemoBank decisions. A box saying "waiting for …" means that
component doesn't exist yet. It never shows made-up rows.

## How the VMs start (`gcp/startup.sh`)

Runs as root on every boot (the worker container uses `--restart on-failure`, so Docker never restarts an
old worker by itself at boot; only this script starts one): install Docker → install Tailscale and join as `vc-pub-<id>` /
`vc-conf-<n>` → check the laptop's Redis is reachable → pull `WORKER_IMAGE` → run it with
`--pool public|confidential --id <vm name>` against `LAPTOP_TS_IP` (Redis 6379, API 8000, MinIO 9000).
Watch it: `gcloud compute instances get-serial-port-output <vm> --zone asia-south1-a | grep vc-startup`.
The worker's own log lines are copied to the serial console as `vc-worker: ...` (password masked), and the
containers present at boot are logged as `container at boot: ...`.
`gcp/shutdown.sh` gives the worker 25 s to stop cleanly (Spot preemption gives 30 s).
Settings and secrets travel as instance metadata, which anyone with compute access to the project
can read. That's acceptable for this student project, but don't reuse these passwords elsewhere.

## Events

`autoscaler/events.py` is the only code that writes events. If Eisha's SQLite in `control/` has an
`events` table it writes there (only the columns her table has). Otherwise it writes to
`infra/autoscaler/events.sqlite`, using a provisional schema: plan §2.1 names the table but not its columns.
Pool samples for the elasticity chart always go to the local file.

## Known gaps (waiting on others)

- **Real cloud proving needs Part 1's MinIO blob backend.** The real worker stores blobs in a local
  folder only (`worker/README.md`, TODO). Cloud VMs can't share segments with the laptop until then.
  The private pool's containers share one Docker volume, so they work today.
- **Control API (Part 2)** is commented out in compose until `control/` has an app. The dashboard's
  jobs, placement and cost sections and both benchmarks wait for it.
- **vc-verify** must be built (`cd worker && cargo build --release --bin vc-verify`) for the verifier page.

## Definition of done: Part 3 checklist

| Line in the plan | How | Status |
|---|---|---|
| One command brings each pool up, one command tears everything down | `infra/up.sh`, `infra/teardown.sh` (+ `public_pool.sh` / `confidential_pool.sh` / compose per pool) | written; cloud run pending your OK |
| Public pool scales up under load and back to zero when idle, shown on the dashboard | autoscaler (tested in dry-run + unit tests) + elasticity chart | live run pending cloud OK |
| High jobs never touch cloud machines, medium never touch normal VMs, shown in the placement log | Part 2 decides; the dashboard shows Eisha's placement events | waiting for Eisha |
| Verifier page validates a receipt without ever seeing the secret | `dashboard/pages/verifier.py` (receipt only, dev mode stripped) | written; needs vc-verify built |
| E1 to E6 graphs built from real CSVs, medians of 3 runs (Part 3: E1, E4) | `bench/e1_scaling.py`, `bench/e4_burst.py`, `bench/plot.py` | written; waiting for the live pipeline |

### Redis users per pool (INTEGRATION_ISSUES #17)

Compose Redis starts through `redis/start.sh`: the admin user (`REDIS_PASSWORD`, laptop only) plus
`vc-private`, `vc-confidential`, `vc-public` (`REDIS_PASSWORD_<POOL>` in `.env`). A pool user can only take
from its own `q:<pool>` and write `worker:` / `processing:` keys whose id starts with its VM prefix
(`private-`, `vc-conf-`, `vc-public-`). Each VM gets only its pool's user in metadata. Proof:
`results/redis_acl_check_stub.log`.

### MinIO: one user per pool (#16)

Blob keys are `<pool>/jobs/<job_id>/...` (contracts addition 12). `minio/init.sh` (the compose `minio-init`
step) creates the bucket and the users `vc-private`, `vc-confidential` and `vc-public` (access key = user name,
secret `MINIO_SECRET_<POOL>` in `.env`). Each one may only GetObject/PutObject on `vc-blobs/<pool>/*`: no
list, no delete, no other pool, no pool-less `jobs/...`. The control API is the only root user (laptop only).
Workers read `BLOB_BACKEND=s3`, `S3_ENDPOINT`, `S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
(`worker/src/blob.rs`):
- compose private workers: `http://minio:9000`, user `vc-private` (`BLOB_BACKEND` in `.env`, default s3;
  `make_control_config.py` gives the control API the same backend);
- VMs: `gcp/startup.sh` reads `vc-s3-*` from instance metadata (`lib.sh vm_metadata`: only that pool's
  user), writes them with the Redis URL to `/run/vc-worker.env` (tmpfs, root, 0600) and starts the worker with
  `--env-file`, `BLOB_BACKEND=s3`, `S3_ENDPOINT=http://<LAPTOP_TS_IP>:9000`.

Who can read a VM's MinIO secret: project members who can view the instance (metadata), any process on that
VM (the metadata server needs no credentials), root on the VM (`/run/vc-worker.env`, `docker inspect`), and
the worker itself (its environment). It is never on a command line or in the serial log. Check:
`minio/access_check.sh` (`results/minio_access_check.log`).

### Serial logs of every VM in a pool

`gcp/serial_watch_pool.sh vc-public- results/<name>_serial` starts `gcp/serial_watch.sh` for each new VM
of the pool (free, read-only); stop it with the pid in `results/<name>_serial.pool.pid`.

### Run limits (backstops)

`vc-conf-N` VMs are created with `--max-run-duration=$VM_MAX_RUN_DURATION` (default 3h) + STOP: GCP stops
them even if the laptop is gone. The public MIG can't have this (GCP refuses MIGs of Spot VMs with a run
limit or DELETE action); it relies on `kill_switch.sh` and a billing budget alert at $5 and $15.

Budget alert (free; emails the billing account's admins; counts spend before free-trial credits; the
billing account is in USD and `billingbudgets.googleapis.com` is already enabled, checked 2026-12-18):

```bash
source infra/lib.sh; load_env
BA=$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingAccountName)')
gcloud billing budgets create --billing-account="${BA#billingAccounts/}" \
  --display-name="vc-cloud 5/15 USD" --budget-amount=15USD \
  --threshold-rule=percent=0.3334 --threshold-rule=percent=1.0 \
  --credit-types-treatment=exclude-all-credits --filter-projects="projects/$PROJECT_ID"
```

`0.3334 x 15 = 5.00 USD`; the period is the calendar month. A budget only sends email: it never stops
anything.
Already in place (checked 2026-12-18): budget "verifiable-cloud 5 and 15 USD" (15 USD, thresholds 0.3333
and 1.0, credits excluded, this project only). Running the command again only makes a duplicate.

