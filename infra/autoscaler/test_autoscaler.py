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


def hb(name, state, pool="public"):
    return {"worker_id": name, "pool": pool, "state": state, "task_id": "t" if state == "busy" else None}


class VictimTests(unittest.TestCase):
    """Scale-down safety: only idle VMs are removed, by name; busy ones never."""

    VMS = [("vc-public-a", "RUNNING"), ("vc-public-b", "RUNNING"), ("vc-public-c", "RUNNING")]

    def test_never_picks_busy(self):
        hbs = [hb("vc-public-a", "busy"), hb("vc-public-b", "idle"), hb("vc-public-c", "idle")]
        victims, busy = A.idle_victims(self.VMS, hbs, "public", 3)
        self.assertEqual(sorted(victims), ["vc-public-b", "vc-public-c"])
        self.assertEqual(busy, ["vc-public-a"])

    def test_stub_prefix_maps_to_vm_name(self):
        hbs = [hb("stub-vc-public-a", "busy"), hb("stub-vc-public-b", "idle"), hb("stub-vc-public-c", "idle")]
        victims, busy = A.idle_victims(self.VMS, hbs, "public", 1)
        self.assertEqual(len(victims), 1)
        self.assertNotIn("vc-public-a", victims)

    def test_booting_and_heartbeatless_go_first(self):
        vms = [("vc-public-a", "RUNNING"), ("vc-public-b", "STAGING"), ("vc-public-c", "RUNNING")]
        hbs = [hb("vc-public-a", "idle")]                       # c RUNNING without heartbeat, b still booting
        victims, _ = A.idle_victims(vms, hbs, "public", 2)
        self.assertEqual(victims, ["vc-public-b", "vc-public-c"])

    def test_other_pool_heartbeats_ignored(self):
        hbs = [hb("vc-public-a", "busy", pool="confidential")]   # same name, wrong pool: not a public worker
        victims, busy = A.idle_victims(self.VMS[:1], hbs, "public", 1)
        self.assertEqual((victims, busy), (["vc-public-a"], []))


class ScaleDownTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        A.gcloud = lambda args, cfg, **kw: self.calls.append(args) or type("P", (), {"stdout": "", "returncode": 0})()

    def live(self, size, vms):
        s = make()
        s.dry, s.cfg = False, {"ZONE": "z"}
        s.read_sizes = lambda: None                             # sizes as set below, no gcloud reads
        s.pub.size = size
        s.public_vms = lambda: vms
        return s

    def down(self, s, queues, hbs):
        run_tick(s, queues, hbs, 1000)                          # cooldown starts
        run_tick(s, queues, hbs, 1061)                          # cooldown over: remove

    def test_deletes_idle_by_name_never_resize_down(self):
        vms = [("vc-public-a", "RUNNING"), ("vc-public-b", "RUNNING"), ("vc-public-c", "RUNNING")]
        s = self.live(3, vms)
        self.down(s, {"public": 0}, [hb("stub-vc-public-a", "busy"), hb("stub-vc-public-b", "idle"),
                                     hb("stub-vc-public-c", "idle")])
        self.assertEqual(s.pub.size, 1)
        self.assertFalse(any("resize" in c for c in self.calls))
        dels = [c for c in self.calls if "delete-instances" in c]
        self.assertEqual(len(dels), 1)
        self.assertIn("--instances=vc-public-b,vc-public-c", dels[0])
        reason = s.sink.events[-1][1]["reason"]
        self.assertIn("removed idle by name: vc-public-b, vc-public-c", reason)

    def test_all_busy_keeps_everything(self):
        s = make(tpw=2)                                         # 3 busy, 2 tasks/worker -> want 2 < 3
        s.dry, s.cfg, s.read_sizes = False, {"ZONE": "z"}, (lambda: None)
        s.pub.size = 3
        s.public_vms = lambda: [(f"vc-public-{c}", "RUNNING") for c in "abc"]
        self.down(s, {"public": 0}, [hb(f"vc-public-{c}", "busy") for c in "abc"])
        self.assertEqual(s.pub.size, 3)
        self.assertEqual(self.calls, [])
        kind, kw = s.sink.events[-1]
        self.assertEqual(kind, "hold")
        self.assertIn("busy", kw["reason"])

    def test_deferred_while_queue_not_empty(self):
        vms = [(f"vc-public-{c}", "RUNNING") for c in "abcd"]
        s = self.live(4, vms)                                   # 1 busy + 2 queued -> want 3 < 4
        self.down(s, {"public": 2}, [hb("vc-public-a", "busy")] + [hb(f"vc-public-{c}", "idle") for c in "bcd"])
        self.assertEqual(s.pub.size, 4)
        self.assertEqual(self.calls, [])
        self.assertIn("deferred", s.sink.events[-1][1]["reason"])

    def test_scale_up_still_resizes(self):
        s = self.live(0, [])
        run_tick(s, {"public": 3}, [], 1000)
        self.assertEqual(s.pub.size, 3)
        self.assertTrue(any("resize" in c and "--size=3" in c for c in self.calls))

    def test_confidential_stops_only_idle_by_name(self):
        s = make(conf_max=2)
        s.dry, s.cfg, s.read_sizes = False, {"ZONE": "z"}, (lambda: None)
        s.conf.size = 2
        s.conf_vms = [("vc-conf-1", "RUNNING"), ("vc-conf-2", "RUNNING")]
        self.down(s, {"confidential": 0}, [hb("stub-vc-conf-1", "busy", "confidential"),
                                           hb("stub-vc-conf-2", "idle", "confidential")])
        stops = [c for c in self.calls if c[:2] == ["compute", "instances"] and "stop" in c]
        self.assertEqual(len(stops), 1)
        self.assertIn("vc-conf-2", stops[0])
        self.assertNotIn("vc-conf-1", stops[0])
        self.assertEqual(s.conf.size, 1)


class PidFileTests(unittest.TestCase):
    def test_pidfile_is_own_pid_and_released(self):
        import os, tempfile
        old = A.PIDF
        with tempfile.TemporaryDirectory() as d:
            A.PIDF = Path(d) / "autoscaler.pid"
            try:
                A.claim_pidfile()
                self.assertEqual(A.PIDF.read_text(), str(os.getpid()))
                A.release_pidfile()
                self.assertFalse(A.PIDF.exists())
                A.PIDF.write_text("999999999")                  # stale pid: not an autoscaler, so reclaimed
                A.claim_pidfile()
                self.assertEqual(A.PIDF.read_text(), str(os.getpid()))
            finally:
                A.PIDF = old


if __name__ == "__main__":
    unittest.main()
