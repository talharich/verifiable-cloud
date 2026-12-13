# Part 2 fixes for `infra/INTEGRATION_ISSUES.md`

Dec 13, 2026 · branch `part2-integration-fixes` · Part 2 (control plane)

This branch fixes every issue that `infra/INTEGRATION_ISSUES.md` assigns to Part 2: #3, #4 (control-plane side), #5, #6, #7, #11 and #12. It also carries the E3 dry-run results. 19 tests pass. A fake-worker run on port 8000 still completes end to end.

## What changed

| # | Issue | Fix | Files |
|---|---|---|---|
| 3 | Rates were for n2d machines (N2D quota is 0) | public **0.0966** USD/h (e2-standard-4 Spot), confidential **0.142** (c2d-standard-4 + AMD SEV), private **0.161** (on-demand e2-standard-4 equivalent). These are Part 3's asia-south1 catalog prices; IP and disk are not included | `control/config.yaml` |
| 4 | Dev-mode (fake) proofs not recorded | Optional `dev_mode` in the task result (**contracts addition 9**), stored as `task.dev_mode`. `job.dev_mode` is `true` if any task said true, `false` if tasks said only false, and `null` if none said either way. Shown in `GET /jobs/{id}` and `GET /jobs/{id}/cost`. The fake worker reports `true` | `control/main.py`, `graph.py`, `db.py`, `metering.py`, `fake_worker.py`, `docs/contracts.md` |
| 5 | Storage defaults differed from compose | Defaults now match `infra/docker-compose.yml`: MinIO at `:9000`, bucket `vc-blobs`, **no committed keys** (set with `VC_S3_ACCESS_KEY` / `VC_S3_SECRET_KEY`, or the generated config). SeaweedFS and `control/s3.json` are removed. `control/dev-compose.yml` is now Redis-only, for working on `control/` alone | `control/config.yaml`, `config.py`, `dev-compose.yml` |
| 6 | Port 8001 vs 8000 | `api_url` defaults to **8000**; `VC_API_URL` overrides it where 8000 is taken | `control/config.yaml`, `config.py` |
| 7 | No requirements file | `control/requirements.txt` (pinned, tested together) and `control/requirements-dev.txt` (tests + model training) | new files |
| 11 | No way to cancel a job | `POST /jobs/{id}/cancel` (optional `{"reason": "..."}`) and `vc cancel <job>`. It removes the job's queued tasks from Redis, marks the job and its open tasks `cancelled`, erases the key and objects, and logs a `cancel` event. A task already running finishes on its worker; its late result is ignored and its output deleted. A job that already ended returns `changed: false`; an unknown job returns 404 | `control/main.py`, `graph.py`, `infra.py`, `cli.py` |
| 12 | `POST /events` had no timestamp | Optional `ts`. Without it, `data.decided_at` is used, so the autoscaler works unchanged; otherwise the receive time. A `data.ts` field is kept as `data.data_ts` | `control/main.py`, `db.py` |

### Also fixed

- **Failed jobs kept running.** When a job failed after 3 attempts, its other open tasks stayed queued and the watchdog could requeue them. Their late results were still processed and could push joins or a finalize for a dead job. They are now marked failed and removed from the queue, and late results for failed or cancelled jobs are ignored.
- **Old databases.** New columns (`dev_mode`) are added to an existing `vc.db` automatically when the API starts, so compose's `infra/.run/control-data/vc.db` keeps working.
- **New status `cancelled`.** It is counted in `GET /jobs/{id}` and `GET /metrics`, and treated as final by `vc submit --wait` and `bench/e3_dry.py`. Part 3's `bench_common.py` already lists it in `FAILED`.

## E3 dry run (included)

`bench/results/e3_dry.csv`: 3 runs per mode on fake workers, 90 of 90 jobs done.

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
python -m pytest control/tests                              # 19 passed
```

`control/tests/test_api.py` covers the migration (it starts from an old-schema `vc.db`), `dev_mode`, cancel (queued and running) and event timestamps. It uses a temporary database and blob folder, and Redis database 15, and is skipped if no Redis is running.

## What others need to do

| Who | What |
|---|---|
| **Part 1** | Send `"dev_mode": true\|false` in every task result (contracts addition 9), from risc0's dev-mode check. Until then real-worker jobs show `dev_mode: null` (unknown) |
| **Part 3** | Optional: `infra/control-api/Dockerfile` can `pip install -r control/requirements.txt`, so compose runs the pinned versions. Nothing else is needed: `make_control_config.py` still overrides the right keys, the old `vc.db` is migrated, and the autoscaler's `decided_at` is used as the event time |
| **Part 3** | Mark #3, #5, #6, #7, #11 and #12 as fixed in `infra/INTEGRATION_ISSUES.md`, and #4 as fixed on the control-plane side |

Still open from the issues file, not Part 2: #1 S3 backend in vc-worker, #2 reproducible image IDs, #8 busy heartbeat before the pop, #9 `fraud_check` guest and the injection classifier, #10 `programs.json` permissions in the image, #13 demo timing.
