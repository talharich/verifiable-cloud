#!/usr/bin/env python3
"""Autoscaler for the public (MIG vc-public) and confidential (vc-conf-*) pools. Private stays fixed.

Every --interval seconds (default 10):
  public:       pending = LLEN q:public + busy public workers (from worker:* heartbeats)
                desired = clamp(ceil(pending / TASKS_PER_WORKER), 0, PUBLIC_MAX_WORKERS)
                up: at once.  down: only after --cooldown s (default 60) of lower load; to 0 when idle.
                applied with: gcloud compute instance-groups managed resize vc-public --size=N
  confidential: same rule, applied by starting/stopping vc-conf-1..N (min 0, max CONF_MAX_WORKERS)
  vCPU limit:   public + confidential vCPUs <= GLOBAL_CPU_CAP - 4 (confidential is decided first,
                because medium jobs may never fall back to public; public gets what is left)

Every decision (scale, cooldown hold, cap, error) goes through events.py (the one events adapter);
every tick also records queue depth / workers per pool for the dashboard's elasticity chart.

  .venv/bin/python infra/autoscaler/autoscaler.py [--dry-run] [--once] [--interval 10] [--cooldown 60]
--dry-run: decide and log only, never calls gcloud; pool sizes are simulated (start at 0).
"""
from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from events import EventSink  # noqa: E402
from vc_common import ceil_div, env_int, gcloud, get_redis, heartbeats, load_env, pool_counts, queue_depths, vcpus_of  # noqa: E402

MIG = "vc-public"


class Pool:
    """Scale state for one cloud pool."""

    def __init__(self, name: str, max_size: int, vcpus: int):
        self.name = name
        self.max = max_size
        self.vcpus = vcpus
        self.size = 0            # current target size (real: read from GCP every tick; dry-run: simulated)
        self.low_since = None    # when desired first dropped below size (cooldown start)
        self.capped_at = None    # last cap logged, so a steady cap isn't logged every tick

    def decide(self, desired: int, now: float, cooldown: float) -> tuple[int, str, str | None]:
        """-> (new_size, reason, kind). kind None = nothing to log."""
        if desired > self.size:
            self.low_since = None
            return desired, f"scale up: want {desired}, have {self.size}", "scale"
        if desired == self.size:
            if self.low_since is not None:
                self.low_since = None
                return self.size, "load back up: cooldown cancelled", "hold"
            return self.size, "", None
        # desired < size
        if self.low_since is None:
            self.low_since = now
            return self.size, f"load dropped (want {desired}): {int(cooldown)} s cooldown started", "hold"
        if now - self.low_since >= cooldown:
            self.low_since = None
            why = "idle: scale to zero" if desired == 0 else f"scale down after {int(cooldown)} s of low load"
            return desired, why, "scale"
        return self.size, "", None


class Autoscaler:
    def __init__(self, args):
        self.a = args
        self.cfg = load_env()
        c = self.cfg
        self.dry = args.dry_run
        self.tpw = max(1, env_int(c, "TASKS_PER_WORKER", 1))
        self.cap = env_int(c, "GLOBAL_CPU_CAP", 32) - 4
        self.pub = Pool("public", env_int(c, "PUBLIC_MAX_WORKERS", 6), vcpus_of(c["PUBLIC_MACHINE"]))
        self.conf = Pool("confidential", env_int(c, "CONF_MAX_WORKERS", 1), vcpus_of(c["CONF_MACHINE"]))
        self.r = get_redis(c)
        self.sink = EventSink()
        self.stop = False
        self._warned = set()

    # ------------------------------------------------------------- GCP reads / writes
    def read_sizes(self) -> None:
        if self.dry:
            return
        p = gcloud(["compute", "instance-groups", "managed", "describe", MIG, f"--zone={self.cfg['ZONE']}",
                    "--format=value(targetSize)"], self.cfg, check=False)
        if p.returncode == 0 and p.stdout.strip().isdigit():
            self.pub.size = int(p.stdout.strip())
        else:
            self.warn_once("nomig", "public", "MIG vc-public not found: run infra/gcp/public_pool.sh up")
        self.conf_vms = self.conf_list()
        self.conf.size = sum(1 for _, s in self.conf_vms if s in ("RUNNING", "STAGING", "PROVISIONING"))

    def conf_list(self) -> list[tuple[str, str]]:
        p = gcloud(["compute", "instances", "list", "--filter=name~'^vc-conf-'", "--format=value(name,status)"],
                   self.cfg, check=False)
        out = []
        for line in (p.stdout or "").splitlines():
            parts = line.split()
            if len(parts) == 2:
                out.append((parts[0], parts[1]))
        return sorted(out)

    def apply_public(self, n: int) -> None:
        if not self.dry:
            gcloud(["compute", "instance-groups", "managed", "resize", MIG, f"--zone={self.cfg['ZONE']}", f"--size={n}"],
                   self.cfg)
        self.pub.size = n

    def apply_conf(self, n: int) -> None:
        if not self.dry:
            vms = self.conf_vms
            running = [v for v, s in vms if s in ("RUNNING", "STAGING", "PROVISIONING")]
            stopped = [v for v, s in vms if s == "TERMINATED"]
            z = f"--zone={self.cfg['ZONE']}"
            if n > len(running):
                todo = stopped[: n - len(running)]
                if len(todo) < n - len(running):
                    self.warn_once("noconf", "confidential", "not enough stopped vc-conf VMs to start: run infra/gcp/confidential_pool.sh up")
                if todo:
                    gcloud(["compute", "instances", "start", *todo, z, "--async"], self.cfg)
                n = len(running) + len(todo)
            elif n < len(running):
                gcloud(["compute", "instances", "stop", *running[n:], z, "--async"], self.cfg)
        self.conf.size = n

    def warn_once(self, key: str, pool: str, msg: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self.log("error", pool, msg)

    def log(self, kind, pool, reason, **kw) -> None:
        tag = "[dry-run] " if self.dry else ""
        print(f"{time.strftime('%H:%M:%S')} {tag}{kind:<5} {pool:<12} {reason}"
              + (f" (queue {kw['queue_depth']}, {kw.get('old_size')} -> {kw.get('new_size')})" if "queue_depth" in kw else ""),
              flush=True)
        self.sink.event(kind, pool=pool, reason=tag + reason, dry_run=self.dry, **kw)

    # ------------------------------------------------------------- one tick
    def tick(self) -> None:
        now = time.time()
        q = queue_depths(self.r)
        counts = pool_counts(heartbeats(self.r))
        try:
            self.read_sizes()
        except Exception as e:
            self.log("error", "-", f"reading GCP sizes failed: {e}")
            return

        # confidential first (medium work can't fall back to public), then public gets the rest
        plan = {}
        for pool in (self.conf, self.pub):
            pending = q[pool.name] + counts[pool.name]["busy"]
            desired = min(ceil_div(pending, self.tpw), pool.max)
            old = pool.size
            new, reason, kind = pool.decide(desired, now, self.a.cooldown)
            # vCPU limit
            used_by_other = 0 if pool is self.conf else plan["confidential"] * self.conf.vcpus
            room = max(0, (self.cap - used_by_other) // pool.vcpus)
            if new > room:
                reason = (reason + "; " if reason else "") + f"capped to {room} by the {self.cap}-vCPU limit"
                new, kind = room, ("scale" if room != old else "cap")
                if kind == "cap" and pool.capped_at == room:
                    kind = None
                pool.capped_at = room
            else:
                pool.capped_at = None
            plan[pool.name] = new
            if kind:
                self.log(kind, pool.name, reason, queue_depth=q[pool.name], old_size=old, new_size=new,
                         busy=counts[pool.name]["busy"], desired=desired)
            if new != old:
                try:
                    (self.apply_conf if pool is self.conf else self.apply_public)(new)
                except Exception as e:
                    self.log("error", pool.name, f"apply {old} -> {new} failed: {e}")

        self.sink.sample("private", q["private"], counts["private"]["alive"], counts["private"]["busy"],
                         counts["private"]["alive"], self.dry)
        self.sink.sample("confidential", q["confidential"], counts["confidential"]["alive"],
                         counts["confidential"]["busy"], self.conf.size, self.dry)
        self.sink.sample("public", q["public"], counts["public"]["alive"], counts["public"]["busy"], self.pub.size, self.dry)
        print(f"{time.strftime('%H:%M:%S')} tick  queues pub={q['public']} conf={q['confidential']} priv={q['private']} | "
              f"workers alive pub={counts['public']['alive']} conf={counts['confidential']['alive']} priv={counts['private']['alive']} | "
              f"size pub={self.pub.size} conf={self.conf.size}" + (" (simulated)" if self.dry else ""), flush=True)

    def run(self) -> int:
        self.r.ping()
        mode = "DRY-RUN (no gcloud, sizes simulated)" if self.dry else "LIVE (calls gcloud)"
        print(f"autoscaler {mode}: every {self.a.interval}s, cooldown {self.a.cooldown}s, tasks/worker {self.tpw}, "
              f"public max {self.pub.max}, confidential max {self.conf.max}, vCPU limit {self.cap}; events -> {self.sink.target}",
              flush=True)
        self.log("start", "-", f"autoscaler started ({'dry-run' if self.dry else 'live'})")
        while not self.stop:
            t0 = time.monotonic()
            try:
                self.tick()
            except Exception as e:  # keep looping: one bad tick must not kill the scaler
                self.log("error", "-", f"tick failed: {type(e).__name__}: {e}")
            if self.a.once:
                break
            while not self.stop and time.monotonic() - t0 < self.a.interval:
                time.sleep(0.2)
        self.log("stop", "-", "autoscaler stopped")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true", help="one tick, then exit")
    ap.add_argument("--interval", type=float, default=10)
    ap.add_argument("--cooldown", type=float, default=60)
    s = Autoscaler(ap.parse_args())

    def on_sig(*_):
        s.stop = True

    signal.signal(signal.SIGTERM, on_sig)
    signal.signal(signal.SIGINT, on_sig)
    return s.run()


if __name__ == "__main__":
    sys.exit(main())
