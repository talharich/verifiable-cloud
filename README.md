# Verifiable Cloud

A distributed zero-knowledge proof engine on **RISC Zero 3.1.0**. A user submits a program and its input, the
cloud runs it, and they get back a **receipt** that anyone can check: it proves the program ran on that input
and produced that output. You don't have to trust the machine that ran it.

Each job goes to one of three worker pools, depending on how secret its input is:

| Sensitivity | Pool | Runs on | Why |
|---|---|---|---|
| high | **private** | our own machine (Docker on the laptop) | the input never leaves it |
| medium | **confidential** | GCP `c2d-standard-4` VMs with AMD SEV (memory encrypted) | the cloud provider can't read it |
| low | **public** | GCP `e2-standard-4` Spot VMs, scaled 0 to N by an autoscaler | cheapest |

**Flagship demo: proof-carrying AI agents.** An AI agent wants to make a bank transfer. DemoBank moves money only
if the agent also sends a proof that the transfer passed a certified safety check: a policy (allowed recipients,
an amount limit) and an injection classifier on the memo. An unsafe action has no proof, so the bank refuses it.
A proof also can't be replayed or reused for a different amount.

Course project for SE-315 (cloud computing), Track A.

## How it works

```
 browser ──► demo console (/ui) ─┐
 AI agent ─► POST /jobs ─────────┤
                                 ▼
                     control plane (FastAPI, laptop)
                     places the job, splits it into tasks:
                     execute → prove ×N → join tree → finalize
                                 │
              ┌──────────── Redis queues ────────────┐
              ▼                  ▼                    ▼
        q:private          q:confidential         q:public
        laptop Docker      SEV VM (GCP)           Spot VMs (GCP, autoscaled)
              └───────── blobs in MinIO (one user per pool) ┘
                                 │
                       receipt ──► vc-verify / DemoBank / verifier page
```

- The cloud VMs reach the laptop's Redis, MinIO and API over **Tailscale**. Each pool has its own Redis and MinIO
  user and can't touch another pool's data.
- Each job's AES key travels only inside its Redis task messages and is never stored in the database.
- If a worker dies, its heartbeat expires and the lease watchdog puts its task back in the queue. A task is retried
  up to 3 times, then the job fails.
- Prices are all-in hourly rates per VM (machine, IP and disk), so the console can show what each job cost.

## Who built what

| Part | Owner | Folders |
|---|---|---|
| 1. zk core, worker, guest programs, demo | Talha | [`guests/`](guests/), [`worker/`](worker/), [`demo/`](demo/) |
| 2. control plane and demo console | Eisha | [`control/`](control/), [`docs/control-plane.md`](docs/control-plane.md), [`docs/part2-*.md`](docs/) |
| 3. cloud, autoscaling, ops, dashboard | Rafay | [`infra/`](infra/), [`dashboard/`](dashboard/) |
| Shared | everyone | [`bench/`](bench/), [`docs/contracts.md`](docs/contracts.md) |

Guest programs: `hash_loop` (a load generator with an adjustable number of loops), `fraud_check` (rules over
transaction rows) and `agent_safety_check` (policy check plus memo classifier, used by DemoBank).

## Run it

Everything runs from **WSL2 Ubuntu** at the repo root. Once:

```bash
python3 -m venv .venv
.venv/bin/pip install -r control/requirements.txt -r infra/requirements.txt
```

### 1. Rehearsal: one machine, free, FAKE proofs

```bash
control/demo_local.sh up          # Redis, control API, fake workers in all 3 pools
# open http://localhost:8000/ui/  (works from the Windows browser too)
.venv/bin/streamlit run dashboard/app.py   # optional: the verifier page at http://localhost:8501
control/demo_local.sh down
```
The fake workers ([`control/fake_worker.py`](control/fake_worker.py)) only pretend to prove. The console shows a
yellow **DEV MODE** banner, and DemoBank and the verifier refuse their receipts. Good for practising the demo;
**never use these numbers as results.**

### 2. Live demo on the laptop: real proofs, no cloud VMs

Needs Docker Desktop (with WSL integration on), a filled-in `infra/.env` (copy
[`infra/.env.example`](infra/.env.example); it holds passwords and is gitignored) with the shared real
`WORKER_IMAGE`, and `cloudflared`.

```bash
infra/demo_up.sh real      # Compose stack + 1 real worker, DemoBank, dashboard, two public tunnels
infra/demo_up.sh status    # what's running + the link
infra/demo_up.sh down      # stops everything it started
```
It prints one **OPEN:** link to the console on Vercel, through a tunnel to this laptop. Through the tunnel the API
answers only the console's own routes, and only with the token in the link
([`control/public_guard.py`](control/public_guard.py)). The token is new every time; share the link like a
password. Details: [`docs/part2-demo.md`](docs/part2-demo.md), "Public link".

### 3. Full cloud: GCP pools and autoscaler (costs money)

Also needs `gcloud` logged in and Tailscale. Steps and prices: [`infra/README.md`](infra/README.md).

```bash
infra/kill_switch.sh arm 120   # safety net: tears everything down after 2 h on its own
infra/up.sh                    # private pool, public MIG at 0 VMs, confidential VM, autoscaler (asks before billing)
infra/teardown.sh              # deletes every VM and lists anything billable left; run it after every session
```

## The demo console

The control plane serves it at `/ui/`: plain HTML and JavaScript ([`control/ui/`](control/ui/)), no build step.
It shows only real state from the database and Redis.

- **Overview**: workers and queues per pool, elasticity charts, submit jobs, event log (where each job went and
  why), each job's task graph as it runs, *Send to DemoBank* for safety jobs, scheduler switch (hybrid or all
  public).
- **Workload**: Low / Normal / Peak buttons that submit a burst, measure it and fill in the rubric's results table
  (CSV download).
- **Economics**: measured cost per pool and per job, provider view (you type in prices), customer view (against
  renting your own VM), the same work in other pools.

The 15-minute run sheet, mapped to rubric sections 3.1 to 3.5: [`docs/part2-demo.md`](docs/part2-demo.md).

## Results

Only real proofs count as results. Fake-proof and stub runs are kept apart and labelled.

| Where | What | Proofs |
|---|---|---|
| [`infra/results/cloud_20261219/`](infra/results/cloud_20261219/) | first GCP session: Low / Normal / Peak with the autoscaler on (3.3), operational scenarios (3.4), economics (3.5) | real, every receipt VALID |
| [`infra/results/cloud_20261219_r2/`](infra/results/cloud_20261219_r2/) | round 2: confidential pool on SEV (with evidence), distributed proving speed-up | real |
| [`demo/evidence/20261219-201229/`](demo/evidence/20261219-201229/) | AI agent and DemoBank: honest transfer accepted, replays refused, hijacked transfer has no proof | real |
| [`bench/results/`](bench/results/) | benchmarks: end-to-end tasks, VM boot time, split and merge steps | real |
| `infra/results/*stub*`, `*_findings.md` | lease, scale-down and per-pool access checks with stub workers | stub: they show that the mechanisms work, not performance |

## Tests

```bash
.venv/bin/python -m pytest control/tests                        # control plane (needs Redis; uses database 15)
.venv/bin/python -m unittest infra/autoscaler/test_autoscaler.py # autoscaler decisions
cd worker && cargo test                                          # worker
```

## Docs

| Doc | What |
|---|---|
| [`docs/contracts.md`](docs/contracts.md) | the interfaces between the parts: job and task messages, blobs, receipts, DemoBank |
| [`docs/control-plane.md`](docs/control-plane.md) | control plane API, placement, task graph, leases, metering |
| [`docs/part2-demo.md`](docs/part2-demo.md) | how to start each setup, and the demo run sheet |
| [`docs/part1-report.md`](docs/part1-report.md) | Part 1 work log: fixes, tests and measured proving results |
| [`worker/README.md`](worker/README.md) | building and running the worker, `vc-verify` |
| [`infra/README.md`](infra/README.md) | pools, autoscaler, costs, security per pool |
| [`demo/agent/README.md`](demo/agent/README.md) | the AI agent demo, and what it does and doesn't show |
| [`infra/INTEGRATION_ISSUES.md`](infra/INTEGRATION_ISSUES.md) | cross-part issues |
