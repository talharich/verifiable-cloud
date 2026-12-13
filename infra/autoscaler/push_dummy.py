#!/usr/bin/env python3
"""STUB TASKS: PLUMBING TEST ONLY. Pushes N contract-2-shaped task messages onto q:<pool>.

Ids start with "stub-" (task_id stub-t-<stamp>-<i>, job_id stub-j-<stamp>). They name a program that
doesn't exist ("stub_dummy"), so only the STUB worker does anything with them; a real vc-worker would
report them as errors.

How long each task "takes" is NOT in the message. The stub worker sleeps STUB_TASK_SECONDS, which it
reads from its own environment when it starts:
  - laptop containers: STUB_TASK_SECONDS in infra/.env, passed by docker-compose.yml
  - cloud VMs: instance metadata vc-stub-task-seconds, copied from infra/.env when the public
    instance template / the confidential VM is CREATED (gcp/startup.sh passes it to the container)
This script only prints the value in infra/.env so you can check it matches what you expect.

Every push is also appended to infra/.run/live_push.log (epoch, pool, count, first id) so the live
test can measure "time from tasks pushed to ...".

  .venv/bin/python infra/autoscaler/push_dummy.py --pool public --count 20
  .venv/bin/python infra/autoscaler/push_dummy.py --pool confidential --count 1
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import INFRA, POOLS, get_redis, load_env  # noqa: E402

ap = argparse.ArgumentParser(description="push STUB tasks (plumbing test only)")
ap.add_argument("--pool", required=True, choices=POOLS)
ap.add_argument("--count", type=int, required=True)
a = ap.parse_args()

cfg = load_env()
r = get_redis(cfg)
q = f"q:{a.pool}"
stamp = time.strftime("%H%M%S")
job = f"stub-j-{stamp}"
msgs = [json.dumps({"task_id": f"stub-t-{stamp}-{a.pool[:4]}-{i}", "job_id": job, "kind": "prove",
                    "pool": a.pool, "program": "stub_dummy",
                    "segment_key": f"jobs/{job}/seg/{i}.bin", "output_key": f"jobs/{job}/rcpt/{i}.bin"})
        for i in range(a.count)]
if not msgs:
    sys.exit("nothing to push (--count 0)")
r.rpush(q, *msgs)
t = time.time()
first = json.loads(msgs[0])["task_id"]
(INFRA / ".run").mkdir(exist_ok=True)
with open(INFRA / ".run" / "live_push.log", "a") as f:
    f.write(f"{t:.3f}\t{a.pool}\t{a.count}\t{first}\n")
print(f"{time.strftime('%H:%M:%S')} pushed {a.count} STUB tasks (plumbing only) to {q}, ids {first}..; "
      f"queue depth now {r.llen(q)}; stub sleep per task = STUB_TASK_SECONDS={cfg.get('STUB_TASK_SECONDS')} "
      f"in infra/.env (VMs use the value from when they were created)")
