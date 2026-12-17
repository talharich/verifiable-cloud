# Live STUB elasticity test, 2026-12-13: findings (STUB / plumbing only, not real proofs)

Data: `autoscale_live_stub.csv` (row every 2 s), `autoscale_live_stub_tasks.csv` (per-task transitions),
chart `autoscale_live_stub.png`. 20 stub tasks to q:public + 1 to q:confidential pushed 11:47:19 (PKT),
stub sleep 60 s, public e2-standard-4 Spot (MIG vc-public, max 6), confidential c2d-standard-4 SEV (vc-conf-1).

## Lost task (bug for E1/E4): FIXED 2026-12-13, confirmed by a live run (below)

- **Task:** `stub-t-114719-conf-0` (q:confidential).
- **When:** taken by `stub-vc-conf-1` at 11:48:23 (busy from 11:48:25), gone from every heartbeat at 11:48:29,
  4 s into a 60 s task. No `POST /tasks/stub-t-114719-conf-0/done` ever reached the control API (all 20
  public tasks did, HTTP 200). The heartbeat for `stub-vc-conf-1` stayed alive throughout (same worker id).
- **Not the scale-down case:** the VM was not stopped until 11:49:45 (stop decision) / 11:49:51 (STOPPING).
  The autoscaler's "busy 0" at 11:48:44 was correct: the task was already lost.
- **Likely cause (inferred, not confirmed; the VM's serial log was deleted with it):** vc-conf-1 was *started
  again* after a stop. The old `vc-worker` container (`--restart unless-stopped`) is restarted by Docker at
  boot, pops the task, then `gcp/startup.sh` step 4 runs `docker rm -f vc-worker` and starts a fresh container
  with the same id, killing the first one mid-task. Fits the data: worker ready only 64 s after the start
  (Docker + image already there) and a busy -> idle switch on the same worker id with no result.
- **Effect for E1/E4:** any confidential (medium) task that arrives while a stopped confidential VM is starting
  can be popped and silently dropped. Nothing re-queues it (issue 8: no BLMOVE / lease).
- **To confirm next run:** capture `gcloud compute instances get-serial-port-output vc-conf-1` during the start
  and `docker ps -a` / `docker logs` on the VM.

## No busy VM deleted on public scale-down

Scale to zero was decided at 11:53:37; the last two public tasks (publ-18, publ-19) had finished at
11:53:23 / 11:53:27 and both reported done. With this load the race didn't happen; it is still possible
(MIG resize picks which VMs to delete).

## Undercount (issue 8)

- The pop-then-busy gap was visible 5 times in 2 s samples (`left_queue_unseen`), each for one sample only.
- None of the 6 autoscaler decisions was based on an undercount: their queue + busy matched the tasks still
  outstanding (checked against the per-task file).

## Launch bug (Part 3, mine): FIXED 2026-12-13

The live autoscaler was started with `setsid nohup ... &`; `$!` was setsid's short-lived parent, so
`infra/.run/autoscaler.pid` held the wrong pid and `teardown.sh` did not stop the autoscaler (stopped by
hand at 11:57:31). Harmless here (MIG and VMs already gone) but the kill switch would have missed it too.
Fix: the autoscaler writes its own pid file (and refuses a second copy); every launch goes through
`infra/autoscaler/run.sh` (up.sh too), and teardown.sh stops it with `run.sh stop` and disarms the kill
switch (which now also records its own pid). Proven: dry-run started with run.sh AND with the old
`setsid nohup` launch (`$!` 5262, real pid 5264): teardown.sh stopped both; in the confirm run below
teardown.sh stopped the live autoscaler (pid 6913) and disarmed the kill switch (pid 5928).

## Fixes (2026-12-13)

- **Restart bug:** `infra/gcp/startup.sh` runs the worker with `--restart on-failure` instead of
  `unless-stopped`: Docker restarts a crashed worker but never starts the old container by itself at boot,
  so after a boot only the startup script starts a worker. Boot now logs `container at boot: ...`, the
  worker's own log goes to the serial console (`vc-worker: ...`, password masked, own systemd unit), and
  shutdown.sh logs the containers it finds.
- **Scale-down safety:** the autoscaler never resizes down blindly: it removes only VMs whose worker is idle
  (or has no heartbeat yet), by name (`instance-groups managed delete-instances vc-public --instances=...`,
  `instances stop <name>` for confidential), keeps busy ones, and removes nothing while that pool's queue
  still has tasks. Unit tests + dry-run only; not yet run live.

## Confirm run (live, STUB, confidential pool only), 2026-12-13 12:17-12:32 PKT

vc-conf-1 created with the fixed startup script, worker seen, stopped; then the live autoscaler
(PUBLIC_MAX_WORKERS=0, no MIG) started and stopped it twice for one stub task each (60 s sleep).
Data: `conf_restart_stub.csv`, `conf_restart_stub_tasks.csv`; serial copies in `infra/.run/confirm_serial_*.log`.

| | cycle 1 | cycle 2 |
|---|---|---|
| task | stub-t-122237-conf-0 | stub-t-122745-conf-0 |
| old container at boot | `state=exited`, restart=on-failure (started 07:19:43 UTC on the create boot) | `state=exited` (started 07:24:02 UTC in cycle 1) |
| worker containers started this boot | 1 (startup.sh, 07:24:02 UTC) | 1 (07:28:58 UTC) |
| task busy (tasks CSV, 2 s samples) | 12:23:53 -> 12:24:55, ~62 s | 12:28:49 -> 12:29:51, ~62 s |
| worker log | took it 07:24:05, reported 07:25:06 UTC HTTP 200 | took it 07:29:01, reported 07:30:02 UTC HTTP 200 |
| done in control-API log | yes (`POST .../done` 200) | yes (200) |
| second container / killed mid-task | no | no |
| stop | after 60 s cooldown, "stopped idle by name: vc-conf-1" | same |
| result | **PASS** | **PASS** |

Notes: the serial console keeps only the current boot (the create boot's lines are in
`confirm_serial_0_create.log`). Cycle 2 caught the shutdown: `vc-shutdown: 07:31:51 stopping worker;
containers:` with an EMPTY list, 43 s after the stop request: Docker was already stopping when our
shutdown script ran. That fits the original bug (a container killed by Docker's own shutdown is not
"stopped", so `unless-stopped` restarted it at the next boot); inferred, not proven.
