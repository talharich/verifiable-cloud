# Live demo: run sheet

The demo is driven from the **demo console** that the control plane serves at `http://<control-host>:8000/ui/`
(plain HTML/JS in `control/ui/`, no build step, works offline). It reads only real state (SQLite job/task
tables, Redis queues and heartbeats) through `/api/*` (`control/ui_api.py`). Rafay's Streamlit dashboard
(`:8501`) stays the place to **verify a receipt**; the console links to it.

| Tab | Rubric section | What it shows |
|---|---|---|
| 1 · Live system | 3.1, 3.2, 3.4 | pools (workers, busy, queue, $/h), elasticity charts, submit form, jobs with task graph, event log, live workers |
| 2 · Workload & elasticity | 3.3 | Low / Normal / Peak buttons: submit a burst, measure, fill the rubric's table; CSV download |
| 3 · Economics | 3.5 | measured cost, provider view (prices → revenue, margin, break-even), customer view (vs own VM), same work in other pools |

Tabs can be bookmarked: `/ui/#live`, `/ui/#load`, `/ui/#econ`.

## Start it

**Real demo (compose + GCP pools).** Bring the stack up as usual (`infra/up.sh`). The console is already in the
`control-api` container (it mounts `control/`): open `http://localhost:8000/ui/`. For the `agent_safety_check` and
`fraud_check` programs the console needs the models in `guests/`; Part 3 (Rafay) needs to add `- ../guests:/app/guests:ro` to the
`control-api` volumes in `infra/docker-compose.yml` (requested in the PR; not edited here), else those two show "not available here" and only
`hash_loop` (or an uploaded input file) can be submitted.

**Rehearsal on one machine (FAKE proofs).**
```bash
control/demo_local.sh up              # Redis + API + fake workers (PRIV=1 CONF=2 PUB=3, SPEED=0.1)
# open http://localhost:8000/ui/      (from Windows: the same URL works with WSL's localhost forwarding)
control/demo_local.sh kill public     # kill -9 a busy public worker (failure)
control/demo_local.sh add public      # one more worker (manual scaling)
control/demo_local.sh restart-api     # restart the control plane mid-job
control/demo_local.sh down
```
Fake workers mark every job `dev_mode`: the console shows a yellow DEV MODE banner and "fake" tags. **Never put
rehearsal numbers in the report**; run the Workload tab again with real workers for the graded table.

## Run sheet (about 15 minutes)

**1. Working system (3.1), 4 min, tab 1**
- Point at the three pools: private = our machine, confidential = SEV VM, public = Spot. Rates are all-in.
- Submit `agent_safety_check`, sensitivity **high** → it lands in **private** (the event log says why).
  Click the job: execute → segments proven in parallel → joins → finalize, boxes turn green live.
- Submit `hash_loop` **low** with 300 loops → **public**; same graph, on Spot workers.
- When done: *Download receipt*, then *Verify in dashboard* (`:8501/verifier`) → VALID. Talha: DemoBank
  accepting / refusing the agent's transfer.
- Design vs implementation differences: see the report section (e.g. confidential pool is 1 SEV VM, not a group).

**2. Deployment and resources (3.2), 2 min, tab 1 + GCP console**
- GCP console: MIG `vc-public` (e2-standard-4 Spot), `vc-conf-1` (c2d-standard-4, AMD SEV), MinIO + Redis per-pool users.
- The "Live workers" panel shows the VM worker ids as they heartbeat; pool cards show the hourly rate per VM.

**3. Workload and elasticity (3.3), 5 min, tab 2**
- Autoscaler running, public pool at 0 VMs. Sensitivity "all low". Run **Low** (3), then **Normal** (10), then **Peak** (30).
- Watch "Workers" climb as the queue builds (VMs boot in ~2 min), then fall back to 0 after the queue empties.
- The Results table fills itself (jobs, peak workers, utilization, completion times, throughput, cost).
  CPU / memory per VM: GCP Cloud Monitoring for the same window (screenshot it). Download the CSV for the report.
- Bottleneck to point out: cold start (~115 s VM boot) dominates Low; Peak is bounded by the MIG max (6).

**4. Operational scenarios (3.4), 3 min, tab 1**
- *Failure*: delete a busy public VM in the GCP console (or `demo_local.sh kill public`). Within ~15-20 s the
  event log shows `requeued prove ... heartbeat of <worker> expired`, the job gets a ↻ mark and still finishes.
- *Service modification without downtime*: switch the scheduler to **all public** in the header, submit a **high**
  job: it goes to public and the red counter "secrets on untrusted VMs" goes up. Switch back to hybrid. This is
  the E3 experiment live: the cost saving of all-public is paid in exposed secrets.
- *Service restart*: `docker compose restart control-api` (or `demo_local.sh restart-api`) during a job: workers
  retry their reports, the lease watchdog covers anything lost; the job finishes.
- Rafay: rolling a new worker image out to `vc-public` (infrastructure change).

**5. Economics (3.5), 2 min, tab 3**
- Measured cost of what was just run (busy seconds × all-in rate), per pool and per job.
- Provider view: type in the Assignment 2 prices per segment and the fixed monthly cost (the fields start
  empty: the console never makes up a price) → revenue, margin,
  break-even jobs/month, profit at 100 … 100,000 jobs/month.
- Customer view: price per job vs renting one always-on prover VM (730 h on-demand); "cheaper below" N jobs/month.
- "Same work, other placements": hybrid vs all-public (cheapest, but exposes secret inputs) vs all-confidential vs all-private.

## What the console does not do
- It does not start VMs: elasticity comes from Part 3's autoscaler; the console only submits load and measures.
- No CPU/memory per VM (not in the heartbeats); use Cloud Monitoring.
- No login: run it on the laptop or behind the firewall rule, like the rest of the control API.
