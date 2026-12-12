#!/usr/bin/env python3
"""Wait until a worker heartbeat (worker:<id> in Redis) whose id contains MATCH appears.

  wait_worker.py MATCH [--timeout 600]      exit 0 when seen, 1 on timeout

Shows a live status line. Used by up.sh (confidential VM pre-warm)."""
import argparse
import sys
import time

sys.path.insert(0, __import__("os").path.dirname(__file__))
from vc_common import Status, get_redis, heartbeats, load_env  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("match")
ap.add_argument("--timeout", type=float, default=600)
a = ap.parse_args()
r = get_redis(load_env())
st = Status(a.timeout, f"waiting for worker '{a.match}' heartbeat ")
while st.elapsed() < a.timeout:
    try:
        hit = [h for h in heartbeats(r) if a.match in str(h.get("worker_id"))]
        state = "redis ok, not seen yet"
    except Exception as e:  # redis down: keep waiting, say so
        hit, state = [], f"redis error: {type(e).__name__}"
    if hit:
        st.done(f"heartbeat seen: {hit[0]}")
        sys.exit(0)
    st.update(f"({state})")
    time.sleep(2)
st.done(f"TIMEOUT: no heartbeat from '{a.match}'")
sys.exit(1)
