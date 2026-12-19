# Part 2 fixes for `infra/INTEGRATION_ISSUES.md`

Dec 13, 2026 · branch `part2-integration-fixes` · Part 2 (control plane)

These fixes cover every issue that `infra/INTEGRATION_ISSUES.md` assigns to Part 2: #3, #4 (control-plane side), #5, #6, #7, #11, #12 and #14. #3's all-in rates and #14 came in a second round (branch `part2-lease-fixes`); the rest were merged in PR #5 with the E3 dry-run results. 25 tests pass. A fake-worker run on port 8000 still completes end to end.

## What changed

| # | Issue | Fix | Files |
|---|---|---|---|
| 3 | Rates were for n2d machines (N2D quota is 0) | All-in per worker VM (machine + external IP + 20 GB balanced disk): public **0.102** USD/h (e2-standard-4 Spot 0.0966 + IP 0.0025 + disk 0.0033), confidential **0.150** (c2d-standard-4 + AMD SEV 0.142 + IP 0.005 + disk 0.0033), private **0.161** (on-demand e2-standard-4 machine price; our own machine has no IP or cloud disk). Part 3's asia-south1 catalog prices | `control/config.yaml` |
| 4 | Dev-mode (fake) proofs not recorded | Optional `dev_mode` in the task result (**contracts addition 9**), stored as `task.dev_mode`. `job.dev_mode` is `true` if any task said true, `false` if tasks said only false, and `null` if none said either way. Shown in `GET /jobs/{id}` and `GET /jobs/{id}/cost`. The fake worker reports `true` | `control/main.py`, `graph.py`, `db.py`, `metering.py`, `fake_worker.py`, `docs/contracts.md` |
| 5 | Storage defaults differed from compose | Defaults now match `infra/docker-compose.yml`: MinIO at `:9000`, bucket `vc-blobs`, **no committed keys** (set with `VC_S3_ACCESS_KEY` / `VC_S3_SECRET_KEY`, or the generated config). SeaweedFS and `control/s3.json` are removed. `control/dev-compose.yml` is now Redis-only, for working on `control/` alone | `control/config.yaml`, `config.py`, `dev-compose.yml` |
| 6 | Port 8001 vs 8000 | `api_url` defaults to **8000**; `VC_API_URL` overrides it where 8000 is taken | `control/config.yaml`, `config.py` |
| 7 | No requirements file | `control/requirements.txt` (pinned, tested together) and `control/requirements-dev.txt` (tests + model training) | new files |
| 11 | No way to cancel a job | `POST /jobs/{id}/cancel` (optional `{"reason": "..."}`) and `vc cancel <job>`. It removes the job's queued tasks from Redis, marks the job and its open tasks `cancelled`, erases the key and objects, and logs a `cancel` event. A task already running finishes on its worker; its late result is ignored and its output deleted. A job that already ended returns `changed: false`; an unknown job returns 404 | `control/main.py`, `graph.py`, `infra.py`, `cli.py` |
| 14 | Lease gaps: a worker dying within ~5 s of taking a task left it stuck forever; a worker restarted under the same id made its task wait the full lease (450 s for a prove) | The watchdog also requeues (a) a queued task that is in no Redis queue and named by no heartbeat, and (b) a running task whose worker is alive but no longer names it. Both only after `orphan_grace_s` (20 s, above the 15 s heartbeat expiry) across checks, so a worker between BLPOP and its busy heartbeat is never mistaken for a lost one. Dead heartbeats and expired leases work as before | `control/leases.py`, `infra.py`, `config.yaml` |
| 16 | Blob keys carried no pool, so S3 access couldn't be limited per pool | Control-plane half: every key is `<pool>/jobs/<job_id>/...` (contracts addition 12): input, segments, receipts, journal, final receipt, and every cleanup prefix. It refuses a pool outside private/confidential/public or a job id that is not a plain name. The fake worker builds its segment and journal keys the same way. Part 1's half (vc-worker) is on `part1-integration-fixes`; both ship in the same PR | `control/graph.py`, `main.py`, `fake_worker.py` |
| 19 | An execute result `ok` with `segments` null marked the task done, then failed with HTTP 500 on `range(None)`; the job stayed `running` with nothing queued, and the watchdog never saw it | The result is checked **before** anything is marked done: an execute must report `segments` as a whole number 1..`max_segments` (4096) and `cycles` null or >= 0. Anything else is treated like a worker error: the task is requeued (attempt +1), and after 3 attempts the job fails, with its key and objects deleted. The worker gets 200, not 500 | `control/graph.py`, `config.yaml`, `tests/test_api.py` |
| 12 | `POST /events` had no timestamp | Optional `ts`. Without it, `data.decided_at` is used, so the autoscaler works unchanged; otherwise the receive time. A `data.ts` field is kept as `data.data_ts` | `control/main.py`, `db.py` |

### Also fixed

- **Failed jobs kept running.** When a job failed after 3 attempts, its other open tasks stayed queued and the watchdog could requeue them. Their late results were still processed and could push joins or a finalize for a dead job. They are now marked failed and removed from the queue, and late results for failed or cancelled jobs are ignored.
- **Old databases.** New columns (`dev_mode`) are added to an existing `vc.db` automatically when the API starts, so compose's `infra/.run/control-data/vc.db` keeps working.
- **New status `cancelled`.** It is counted in `GET /jobs/{id}` and `GET /metrics`, and treated as final by `vc submit --wait` and `bench/e3_dry.py`. Part 3's `bench_common.py` already lists it in `FAILED`.

## E3 dry run (included)

`infra/results/e3_dry.csv` (moved there by Part 3: `bench/results/` holds real runs only): 3 runs per mode on fake workers, 90 of 90 jobs done.

| Mode | Secrets seen by untrusted machines |
|---|---|
| all_public | **5** (2 high + 3 medium) |
| all_private | **0** |
| hybrid | **0** |

Only this column is a real result. Time and cost come from fake workers and were computed with the old rates; they need the real run on the cloud pools. `fraud_check` ran as `hash_loop` because its guest doesn't exist yet.

## Tests

```bash
pip install -r control/requirements-dev.txt
redis-server --save "" --appendonly no --daemonize yes     # the API tests need a local Redis
python -m pytest control/tests                              # 25 passed
```

`control/tests/test_api.py` covers the migration (it starts from an old-schema `vc.db`), `dev_mode`, cancel (queued and running) and event timestamps. `control/tests/test_leases.py` drives the watchdog with a fake clock: popped-then-died, restarted worker, worker on another task, busy worker kept until its lease, dead heartbeat. It uses a temporary database and blob folder, and Redis database 15, and is skipped if no Redis is running.

## What others need to do

| Who | What |
|---|---|
| **Part 1** | Send `"dev_mode": true\|false` in every task result (contracts addition 9), from risc0's dev-mode check. Until then real-worker jobs show `dev_mode: null` (unknown) |
| **Part 3** | Optional: `infra/control-api/Dockerfile` can `pip install -r control/requirements.txt`, so compose runs the pinned versions. Nothing else is needed: `make_control_config.py` still overrides the right keys, the old `vc.db` is migrated, and the autoscaler's `decided_at` is used as the event time |
| **Part 3** | Mark #3, #5, #6, #7, #11, #12 and #14 as fixed in `infra/INTEGRATION_ISSUES.md`, #4 as fixed on the control-plane side, and #16 as fixed on both sides once `part1-integration-fixes` is merged. Then create the per-pool MinIO users on `vc-blobs/<pool>/*` |
| **Everyone** | When deploying #16: let running jobs finish (or `vc cancel` them) before switching the control plane and the workers together. Old in-flight jobs use `jobs/<id>/...` keys that the new worker does not build |

Still open from the issues file, not Part 2: #1 S3 backend in vc-worker, #2 reproducible image IDs, #8 busy heartbeat before the pop (now only a 20 s delay, see #14), #9 `fraud_check` guest and the injection classifier, #10 `programs.json` permissions in the image, #13 demo timing.
