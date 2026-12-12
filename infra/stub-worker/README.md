# Stub worker: PLUMBING TEST ONLY

**This worker proves nothing.** It exists so the Part 3 plumbing (queues, heartbeats, the
autoscaler, VM startup scripts, the dashboard) can be tested before the real `vc-worker` image
(Part 1, `worker/Dockerfile`) is built and wired to MinIO.

What it does, per the shared contracts (`docs/contracts.md`):

| Contract | Stub behaviour |
|---|---|
| 2. task message | `BLPOP q:<pool>` (2 s timeout), one JSON task at a time |
| 4. heartbeat | `SET worker:<id> {...} EX 15` every 5 s, and at once on idle/busy changes |
| 3. task result | sleeps `STUB_TASK_SECONDS`, then `POST $CONTROL_URL/tasks/{id}/done` with `status: ok`; if the API is down (or `CONTROL_URL` unset) it only logs the result |

- Worker ids always start with `stub-` so stubs are recognisable everywhere (dashboard, Redis).
- It never reads/writes blobs and leaves `segments`/`cycles` empty: it would be making them up.
- SIGTERM: finishes the current sleep, reports, deletes its heartbeat, exits 0.
- **Never** put stub timings in `bench/results/` or graphs. Scripts that record CSV rows tag them `worker_kind=stub` and write them under `infra/results/` instead.

Same command line as `vc-worker` (`--pool <name> [--id ID]`), so switching `WORKER_IMAGE` to the
real image is the only change needed.

```bash
# local, no Docker (needs Redis):
REDIS_URL=redis://:PASSWORD@127.0.0.1:6379/0 python3 infra/stub-worker/worker.py --pool private
# image:
infra/push_image.sh          # builds and pushes $WORKER_IMAGE (stub) to GHCR
```
