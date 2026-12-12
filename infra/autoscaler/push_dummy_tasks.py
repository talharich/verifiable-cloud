#!/usr/bin/env python3
"""DUMMY TASKS: PLUMBING TEST ONLY. Pushes contract-2-shaped task messages onto q:<pool>.

They name a program that doesn't exist ("stub_dummy"), so only the STUB worker does anything with
them (sleeps, reports). A real vc-worker would report them as errors. ids start with "dummy-".

  .venv/bin/python infra/autoscaler/push_dummy_tasks.py --pool public --count 12
  .venv/bin/python infra/autoscaler/push_dummy_tasks.py --pool public --clear     # empty the queue
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import POOLS, get_redis, load_env  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--pool", required=True, choices=POOLS)
ap.add_argument("--count", type=int, default=10)
ap.add_argument("--clear", action="store_true", help="delete every message in q:<pool> (dummy or not!)")
a = ap.parse_args()
r = get_redis(load_env())
q = f"q:{a.pool}"
if a.clear:
    n = r.llen(q)
    r.delete(q)
    print(f"cleared {q} ({n} messages)")
    sys.exit(0)
job = f"dummy-j-{int(time.time())}"
msgs = [json.dumps({"task_id": f"dummy-t-{job[8:]}-{i}", "job_id": job, "kind": "prove", "pool": a.pool,
                    "program": "stub_dummy", "segment_key": f"jobs/{job}/seg/{i}.bin",
                    "output_key": f"jobs/{job}/rcpt/{i}.bin"}) for i in range(a.count)]
if msgs:
    r.rpush(q, *msgs)
print(f"pushed {a.count} DUMMY tasks (plumbing test only) to {q}; queue depth now {r.llen(q)}")
