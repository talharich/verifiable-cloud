"""Unit tests for the autoscaler's decisions (no Redis, no gcloud: dry-run with fake inputs).

  .venv/bin/python -m unittest infra/autoscaler/test_autoscaler.py -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import autoscaler as A  # noqa: E402


class FakeSink:
    def __init__(self):
        self.events, self.samples = [], []

    def event(self, kind, **kw):
        self.events.append((kind, kw))

    def sample(self, *a):
        self.samples.append(a)


class Args:
    dry_run, once, interval, cooldown = True, True, 10, 60


def make(tpw=1, cap=32, pub_max=6, conf_max=1, pub_vcpu=4, conf_vcpu=4):
    s = object.__new__(A.Autoscaler)
    s.a, s.dry, s.tpw, s.cap = Args(), True, tpw, cap - 4
    s.pub = A.Pool("public", pub_max, pub_vcpu)
    s.conf = A.Pool("confidential", conf_max, conf_vcpu)
    s.r, s.sink, s.stop, s._warned, s.cfg = None, FakeSink(), False, set(), {}
    return s


class Clock:
    t = 1000.0


def run_tick(s, queues, hbs, at):
    A.queue_depths = lambda r: {"private": 0, "confidential": 0, "public": 0, **queues}
    A.heartbeats = lambda r: hbs
    A.time.time = lambda: at
    s.tick()


def busy(pool, n):
    return [{"worker_id": f"{pool}-{i}", "pool": pool, "state": "busy", "task_id": "t"} for i in range(n)]


class DecideTests(unittest.TestCase):
    def test_up_immediately(self):
        p = A.Pool("public", 6, 4)
        self.assertEqual(p.decide(3, 0, 60)[0], 3)

    def test_down_only_after_cooldown(self):
        p = A.Pool("public", 6, 4)
        p.size = 4
        new, why, kind = p.decide(1, 0, 60)
        self.assertEqual((new, kind), (4, "hold"))          # cooldown starts, size kept
        self.assertEqual(p.decide(1, 30, 60)[0], 4)          # still cooling down
        new, why, kind = p.decide(1, 61, 60)
        self.assertEqual((new, kind), (1, "scale"))
        self.assertIn("scale down", why)

    def test_cooldown_cancelled_when_load_returns(self):
        p = A.Pool("public", 6, 4)
        p.size = 4
        p.decide(0, 0, 60)
        self.assertEqual(p.decide(4, 30, 60)[2], "hold")     # back to 4: cooldown cancelled
        self.assertEqual(p.decide(0, 70, 60)[0], 4)          # new cooldown starts fresh at 70
        self.assertEqual(p.decide(0, 131, 60)[0], 0)

    def test_idle_goes_to_zero(self):
        p = A.Pool("public", 6, 4)
        p.size = 2
        p.decide(0, 0, 60)
        new, why, _ = p.decide(0, 60, 60)
        self.assertEqual(new, 0)
        self.assertIn("zero", why)


class TickTests(unittest.TestCase):
    def test_queue_plus_busy_and_max(self):
        s = make()
        run_tick(s, {"public": 3}, busy("public", 2), 1000)   # pending 5
        self.assertEqual(s.pub.size, 5)
        run_tick(s, {"public": 50}, [], 1010)                  # clamp to max 6
        self.assertEqual(s.pub.size, 6)

    def test_tasks_per_worker(self):
        s = make(tpw=4)
        run_tick(s, {"public": 9}, [], 1000)                   # ceil(9/4) = 3
        self.assertEqual(s.pub.size, 3)

    def test_vcpu_cap_confidential_first(self):
        # cap 20 -> 16 usable; confidential 1 x 4 vCPU leaves room for 3 public x 4 vCPU
        s = make(cap=20)
        run_tick(s, {"public": 10, "confidential": 1}, [], 1000)
        self.assertEqual(s.conf.size, 1)
        self.assertEqual(s.pub.size, 3)
        self.assertTrue(any("vCPU limit" in kw["reason"] for k, kw in s.sink.events))
        self.assertLessEqual(s.pub.size * 4 + s.conf.size * 4, 16)

    def test_default_limits_fit_28(self):
        s = make()  # 6 x 4 + 1 x 4 = 28 = 32 - 4
        run_tick(s, {"public": 100, "confidential": 5}, [], 1000)
        self.assertEqual((s.pub.size, s.conf.size), (6, 1))

    def test_full_cycle_logs_every_decision(self):
        s = make()
        run_tick(s, {"public": 4}, [], 1000)
        run_tick(s, {"public": 0}, busy("public", 4), 1010)    # still busy: no change
        run_tick(s, {"public": 0}, [], 1020)                   # idle: cooldown starts
        run_tick(s, {"public": 0}, [], 1050)
        run_tick(s, {"public": 0}, [], 1080)                   # 60 s later: to zero
        self.assertEqual(s.pub.size, 0)
        kinds = [(k, kw["pool"], kw.get("old_size"), kw.get("new_size")) for k, kw in s.sink.events]
        self.assertEqual(kinds, [("scale", "public", 0, 4), ("hold", "public", 4, 4), ("scale", "public", 4, 0)])
        for _, kw in s.sink.events:
            for f in ("queue_depth", "old_size", "new_size", "reason"):
                self.assertIn(f, kw)
        self.assertEqual(len(s.sink.samples), 15)              # 3 pools x 5 ticks


if __name__ == "__main__":
    unittest.main()
