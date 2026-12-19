# Live idle-only scale-down test (STUB image, plumbing only), 2026-12-13 13:52-13:59

STUB worker `ghcr.io/abdurrafay2006/vc-stub-worker:latest` (sleeps 120 s per task, proves nothing).
Public pool only (CONF_MAX_WORKERS=0), max 6 e2-standard-4 Spot, cooldown 60 s, 1 task per worker.
VMs logged in to Redis as the new per-pool user `vc-public` (INTEGRATION_ISSUES #17).
8 tasks pushed at 13:52:12 (`stub-t-135212-publ-0..7`).

## Result: PASS

| check | evidence | ok |
|---|---|---|
| 6 VMs come up, 6 tasks run | audit `13:52:40 resize 6`; tasks CSV: publ-0..5 busy 13:54:15-21 on 6 VMs | yes |
| 2 VMs take round 2, 4 go idle | tasks CSV 13:56:17: publ-7 busy on xc2t, publ-6 on rjd1; heartbeats 13:57:54: xc2t/rjd1 busy, others idle | yes |
| the 4 idle VMs removed by name, the 2 busy kept | autoscaler 13:57:43 `removed idle by name: vc-public-1p77, 2zkb, 7qcf, gr7k (6 -> 2)`; audit `deleteInstances` same 4 names; instances 13:57:54: those 4 STOPPING, rjd1 + xc2t RUNNING | yes |
| both round-2 tasks reach done | serial: rjd1 `reported stub-t-135212-publ-6 -> HTTP 200` (08:58:30 UTC), xc2t `publ-7 -> HTTP 200` (08:58:31 UTC); API log: all 8 `/tasks/.../done` HTTP 200 | yes |
| then those 2 removed, group ends at 0 | autoscaler 13:59:38 `idle: scale to zero; removed idle by name: vc-public-rjd1, vc-public-xc2t (2 -> 0)`; audit `deleteInstances` rjd1, xc2t; target size 0 | yes |
| no resize-down while busy or queued | audit log has exactly one `resize` (to 6) and two `deleteInstances`; both deletes ran with queue 0 and named only idle VMs | yes |

GCP audit log (Admin Activity, `scaledown_live_stub_audit.txt`; the laptop clock is ~10-12 s behind GCP and the VMs):
```
13:51:21  insert             0
13:52:40  resize             6
13:57:53  deleteInstances    vc-public-1p77, vc-public-2zkb, vc-public-7qcf, vc-public-gr7k
13:59:49  deleteInstances    vc-public-rjd1, vc-public-xc2t
```

## Backstop (cloud-side run limit)
- Public: none, by decision (option C). GCP refuses a MIG whose Spot template has a run limit
  ("Spot virtual machines with set termination time cannot be used with Managed Instance Groups") or
  DELETE as the termination action. A live VM shows only `provisioningModel: SPOT`,
  `instanceTerminationAction: STOP` (`scaledown_live_stub_scheduling.txt`). Backstops instead: the laptop
  kill switch and a billing budget (emails at $5 and $15, counting spend before free-trial credits).
- vc-conf-1: `--max-run-duration=$VM_MAX_RUN_DURATION` (3h) + STOP is in `gcp/confidential_pool.sh`;
  not exercised here (confidential max 0), so not yet seen on a live SEV VM.

## Cost
From the audit log: 6 VMs created 13:52:40; 4 deleted 13:57:53 (5.2 min each), 2 deleted 13:59:49
(7.15 min each) = 35.2 VM-minutes x 0.1024 USD/h (Spot machine + IP + disk) = **about 0.06 USD**.

## Notes
- Serial logs of all 6 VMs saved before deletion (`scaledown_live_stub_serial_vc-public-*.log`); the
  shutdown-script lines of deleted VMs are not captured (the watcher stops reading once a VM is going).
- Files: `scaledown_live_stub.csv` (2 s samples), `_tasks.csv` (task transitions), `_api_done.log`,
  `_audit.json/.txt`, `_scheduling.txt`, `_serial_*.log`; autoscaler log `infra/.run/scaledown_autoscaler.log`.
