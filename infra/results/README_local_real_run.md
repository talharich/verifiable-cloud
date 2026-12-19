# local_real_run.csv: what the columns mean

Single test runs on Talha's laptop for Part 3 (Windows + WSL2, Docker Desktop, 12 threads, about 7.4 GiB
for WSL), written by `infra/local_real_run.py`. **Not benchmarks** (one run each, no medians), so they live in
`infra/results/`, not `bench/results/`. Every row is a REAL proof (`RISC0_DEV_MODE=0`); the script refuses
to run if a worker has dev mode on, and `dev_mode` is the value the worker itself reported.

Stack: `infra/docker-compose.yml` (Redis with per-pool users, MinIO with per-pool users, Eisha's control API
from `control/`, 1 private worker), worker image `ghcr.io/abdurrafay2006/vc-worker:d6dbc79b2fb0`;
`vc-verify` and `programs.json` copied out of that same image (`infra/extract_verifier.sh` -> `infra/.run/vc/`).

| column | meaning |
|---|---|
| label | name of the run (`hashloop_400`, `agent_safety_honest`) |
| mode | `real` = real proofs (dev mode off) |
| job_id | the control plane's job id |
| program / sensitivity / pool | guest program, the sensitivity it was submitted with, and the pool the control plane placed it on (high -> private) |
| row | `task:<kind>` = one task of the job (execute, prove, join, finalize); `job:submit_to_receipt` = the whole job |
| segments | for a prove: which segment; for a join: which range of segments it merges; for the job row: how many segments the job had |
| worker_id / machine | which worker ran the task and on what machine |
| attempt | 1 = first try (2+ would mean a retry) |
| status | the task's / job's final state |
| dev_mode | what the worker reported: `0` = false = real proof (SQLite stores booleans as 0/1); the job row = any task was dev mode |
| seconds | task rows: worker-reported end - start (Unix time, from the task result). Job row: from just before `POST /jobs` until `GET /jobs/{id}/receipt` returned the receipt, measured by the client (status polled every 0.5 s, so up to ~0.5 s of it is polling) |
| started_at / ended_at | Unix seconds of the above |
| output_key | where the task wrote its result in MinIO (`<pool>/jobs/<job_id>/...`) |
| n_samples | how many 5-second samples fell inside that task's time window (a task under 5 s can have 0: CPU/memory cells then empty) |
| cpu_avg_pct_of_1_thread / cpu_peak_pct_of_1_thread | `docker stats` CPU % of the worker container, average and highest sample; 100 = one thread fully busy, the most is 1200 on this 12-thread laptop |
| cpu_avg_pct_of_machine / cpu_peak_pct_of_machine | the same divided by 12 = share of the whole laptop's CPU |
| mem_peak_gib | highest memory use of the worker container in those samples, GiB (docker stats) |
| verify | job row only: `vc-verify <receipt> --program <name> --programs infra/.run/vc/programs.json` with `RISC0_DEV_MODE=0`: VALID or INVALID |
| image | the worker image the container ran |

Other files per run (in `logs/`, named `<label>_<job_id>_...`): `_verify.txt` (vc-verify command + output),
`_minio_objects.txt` (every object seen in MinIO under the job's prefix while it ran, sampled every 5 s; the
control plane deletes all but receipt and journal at the end), `_events.txt` (the control plane's event log for
the job, incl. the placement decision), `_vc-worker-1.log` (worker log for that window). Raw 5 s samples:
`local_real_run_samples.csv` (ts, container, CPU % of one thread, memory GiB). Receipts: `receipts/`.
