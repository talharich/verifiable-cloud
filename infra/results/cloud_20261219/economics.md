# Rubric 3.5: measured cost, first real cloud session (2026-12-19)

For Eisha (cost model, docs/models.md). Every number here comes from files in this folder. Nothing is
estimated except the rates, which are Google's published prices.

## Source of each number

| What | Where it comes from |
|---|---|
| VM lifetimes | **Cloud Audit Logs**: `compute.instances.insert` and `compute.instances.delete` (last operation step) for every `vc-*` VM of the session. `cost_vms.csv` has one row per VM lifetime: name, created, deleted, VM-seconds, USD |
| Rate | `control/config.yaml` `rates_usd_per_hour`. **public 0.102 $/h** = e2-standard-4 Spot 0.0966 + Spot external IP 0.0025 + 20 GB pd-balanced 0.0033, from the **Google Cloud Billing Catalog, asia-south1, prices effective 2026-12-11**. **private 0.161 $/h** = an on-demand e2-standard-4 machine; that is Eisha's stated assumption for pricing the laptop, which costs nothing in cash. Spot prices can change daily, and I did not re-read the catalog tonight |
| Proof times | `prove_s` of every VALID, dev_mode-0 job in `*_jobs.csv`. agent_safety_check is 1 segment, so 1 prove task = 1 proof unit |
| Per-scenario VM-seconds | `timeline.csv` (2 s rows): VMs RUNNING x seconds, from the scenario's first submit to its last job done (`rubric_3_3.csv`) |

VM-seconds run from the end of the insert to the end of the delete. GCP starts billing at RUNNING
(about 20 s later) and stops at STOPPED, so these costs are a slight **upper bound**.

## Whole session (21:01 to 22:25, everything included)

19 VM lifetimes, **13,694 VM-seconds = 3.80 VM-hours, x $0.102/h = $0.388**. That covers the first
job, Low/Normal/Peak, both rolling-update runs, the failure test, boot times, autoscaler cooldowns and
idle VMs. It produced **32 VALID public proofs**, so the bill per useful proof was **$0.0121**: about 2x
the pure prove cost below, because VMs boot, wait and cool down, and the ops tests replaced VMs on
purpose. Files: `cost_summary.json`, `cost_vms.csv`.

## Per scenario (rubric 3.3, autoscaler ON, max 3 VMs)

| Scenario | Public jobs | Public VM-s | Prove s in them | VM time spent proving | Cost | $ per job | $ per 1000 jobs |
|---|---|---|---|---|---|---|---|
| Low | 2 | 724 | 427.1 | 59.0 % | $0.0205 | $0.0103 | $10.26 |
| Normal | 6 | 1608 | 1269.3 | 78.9 % | $0.0456 | $0.0076 | $7.59 |
| Peak | 15 | 3632 | 3159.4 | 87.0 % | $0.1029 | $0.0069 | $6.86 |

(`economics_scenarios.csv`.) The more load there is, the cheaper each proof gets: with a deeper queue,
a VM spends less of its billed time booting or idle. That is the autoscaler paying for itself. Scale to
0 means an idle pool costs $0.

## Against the A2 report's 55 worker-seconds per proof unit

The A2 report's figure (55 worker-seconds per proof unit) is quoted from Talha's prompt; the A2 report
itself is not in this repo.

| Worker | VALID proofs | Prove s per unit (min / avg / max) | Measured / A2 | $ per proof at measured s | $ per proof at A2's 55 s |
|---|---|---|---|---|---|
| e2-standard-4 Spot (GCP, asia-south1-a) | 32 | 208.0 / 211.6 / 226.8 | **3.85x** | $0.00599 | $0.00156 |
| laptop container (1 worker) | 3 | 73.8 / 79.5 / 84.1 | 1.44x | $0.00355 (at the assumed 0.161/h) | $0.00246 |

(`cost_per_proof.csv`.) What follows for the model:

- **A2's 55 s is optimistic by 3.85x on the machine we actually rent.** An e2-standard-4 (4 vCPU) proves
  one agent_safety_check segment in about 212 s, very steadily (208 to 227 s over 32 proofs). The
  laptop's 1 worker takes about 80 s. Cost models should use **212 worker-seconds per unit on e2-standard-4**.
- Pure prove cost: **$0.0060 per proof** on public Spot. With real autoscaler overhead it is
  $0.0069 to $0.0103 per job (above), and the whole session, ops tests included, came to $0.0121.
- `control/config.yaml` `expected_seconds.prove: 150` (lease = 3x = 450 s) still covers 212 s, with
  2.1x headroom. A bigger program (several segments, or a higher po2) would need its own number.
- The rubric 3.3 runs put PEAK cost at about **$0.10 for 15 jobs in 21 min** on 3 Spot VMs. The project
  budget ("verifiable-cloud 5 and 15 USD") is not a constraint at this scale.

## Not measured

- The confidential pool (c2d + AMD SEV): not deployed this session, so there is no measured rate or proof time.
- The real invoice: the billing account cannot be read with this account, so these are rate x time, not
  the invoice. The invoice shows up in Billing reports about a day later.
