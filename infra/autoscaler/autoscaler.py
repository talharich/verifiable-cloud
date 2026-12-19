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
  scale-down:   NEVER a blind resize. Only VMs whose worker is idle (or has no heartbeat yet) are removed,
                BY NAME: public with `instance-groups managed delete-instances vc-public --instances=...`,
                confidential with `instances stop <name>`. Busy VMs are kept (a later tick retries, after a
                new cooldown), and nothing is removed while that pool's queue still has tasks (an idle worker
                may be popping one right now; issue 8). Scale-up still uses `resize`.
  pid file:     infra/.run/autoscaler.pid is written by this process itself (its own pid), and it refuses
                to start while another autoscaler is alive. Start/stop it with infra/autoscaler/run.sh.

Every decision (scale, cooldown hold, cap, error) goes through events.py (the one events adapter);
every tick also records queue depth / workers per pool for the dashboard's elasticity chart.

  .venv/bin/python infra/autoscaler/autoscaler.py [--dry-run] [--once] [--interval 10] [--cooldown 60]
--dry-run: decide and log only, never calls gcloud; pool sizes are simulated (start at 0).
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from events import EventSink  # noqa: E402
from vc_common import INFRA, ceil_div, env_int, gcloud, get_redis, heartbeats, load_env, pool_counts, queue_depths, vcpus_of  # noqa: E402

MIG = "vc-public"
PIDF = INFRA / ".run" / "autoscaler.pid"
STARTING = ("PROVISIONING", "STAGING")


def vm_of(worker_id: str) -> str:
    """Worker id -> VM name. VMs run the worker with --id <vm name>; the stub prefixes 'stub-'."""
    return worker_id[len("stub-"):] if worker_id.startswith("stub-") else worker_id


def idle_victims(vms: list[tuple[str, str]], hbs: list[dict], pool: str, k: int) -> tuple[list[str], list[str]]:
    """Pick at most k VMs that are safe to remove: never one whose worker heartbeat says busy.
    Order: VMs still booting, then RUNNING VMs with no heartbeat yet (no worker = no task), then idle ones.
    -> (victims, busy VM names kept)."""
    state = {vm_of(str(h.get("worker_id", ""))): h.get("state") for h in hbs if h.get("pool") == pool}
    busy = [n for n, _ in vms if state.get(n) == "busy"]
    booting = [n for n, st in vms if n not in state and st in STARTING]
    no_hb = [n for n, st in vms if n not in state and st not in STARTING]
    idle = [n for n, _ in vms if n in state and state[n] != "busy"]
    return (booting + no_hb + idle)[:max(0, k)], busy


def pid_alive_autoscaler(pid: int) -> bool:
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return any(a.endswith(b"autoscaler/autoscaler.py") for a in argv)


def claim_pidfile() -> None:
    if PIDF.exists():
        try:
            other = int(PIDF.read_text().strip())
        except ValueError:
            other = 0
        if other and other != os.getpid() and pid_alive_autoscaler(other):
            raise SystemExit(f"another autoscaler is running (pid {other}): stop it first (infra/autoscaler/run.sh stop)")
    PIDF.parent.mkdir(parents=True, exist_ok=True)
    tmp = PIDF.with_suffix(".tmp")
    tmp.write_text(str(os.getpid()))
    tmp.replace(PIDF)


def release_pidfile() -> None:
    try:
        if PIDF.read_text().strip() == str(os.getpid()):
            PIDF.unlink()
    except OSError:
        pass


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

    def public_vms(self) -> list[tuple[str, str]]:
        """(name, status) of every VM in the MIG. Dry-run: simulated from public heartbeats, padded to size."""
        if self.dry:
            return self.simulated_vms("public", self.pub.size)
        p = gcloud(["compute", "instance-groups", "managed", "list-instances", MIG, f"--zone={self.cfg['ZONE']}",
                    "--format=value(name.basename(),instanceStatus)"], self.cfg)
        return [tuple(line.split()[:2]) for line in p.stdout.splitlines() if len(line.split()) >= 2]

    def simulated_vms(self, pool: str, size: int) -> list[tuple[str, str]]:
        names = sorted({vm_of(str(h.get("worker_id"))) for h in heartbeats(self.r) if h.get("pool") == pool})[:size]
        return [(n, "RUNNING") for n in names] + [(f"sim-{pool}-{i}", "RUNNING") for i in range(size - len(names))]

    def choose_victims(self, pool: str, vms: list[tuple[str, str]], k: int) -> tuple[list[str], str]:
        """Fresh Redis read right before removing anything. -> (names to remove, note if fewer than k)."""
        q = queue_depths(self.r)[pool]
        if q > 0:
            return [], f"scale-down deferred: {q} task(s) still in q:{pool} (an idle worker may be taking one)"
        victims, busy = idle_victims(vms, heartbeats(self.r), pool, k)
        note = ""
        if len(victims) < k:
            note = f"kept {k - len(victims)} VM(s) that are busy: {', '.join(busy) or '?'} (retried after a new cooldown)"
        return victims, note

    def apply_public(self, n: int) -> str:
        """Scale up: MIG resize. Scale down: delete only idle VMs, by name. Sets pub.size to what was applied."""
        old = self.pub.size
        z = f"--zone={self.cfg.get('ZONE')}"
        if n >= old:
            if not self.dry:
                gcloud(["compute", "instance-groups", "managed", "resize", MIG, z, f"--size={n}"], self.cfg)
            self.pub.size = n
            return ""
        victims, note = self.choose_victims("public", self.public_vms(), old - n)
        if victims and not self.dry:
            gcloud(["compute", "instance-groups", "managed", "delete-instances", MIG, z,
                    f"--instances={','.join(victims)}"], self.cfg)
        self.pub.size = old - len(victims)
        removed = f"removed idle by name: {', '.join(victims)}" if victims else ""
        return "; ".join(x for x in (removed, note) if x)

    def apply_conf(self, n: int) -> str:
        """Start stopped vc-conf VMs to grow; to shrink, stop only VMs whose worker is idle, by name."""
        old = self.conf.size
        z = f"--zone={self.cfg.get('ZONE')}"
        if self.dry:
            vms = self.simulated_vms("confidential", old)
            running, stopped = [v for v, _ in vms], []
        else:
            vms = self.conf_vms
            running = [v for v, s in vms if s in ("RUNNING", "STAGING", "PROVISIONING")]
            stopped = [v for v, s in vms if s == "TERMINATED"]
        if n > old:
            if self.dry:
                self.conf.size = n
                return ""
            todo = stopped[: n - len(running)]
            if len(todo) < n - len(running):
                self.warn_once("noconf", "confidential", "not enough stopped vc-conf VMs to start: run infra/gcp/confidential_pool.sh up")
            if todo:
                gcloud(["compute", "instances", "start", *todo, z, "--async"], self.cfg)
            self.conf.size = len(running) + len(todo)
            return f"started {', '.join(todo)}" if todo else ""
        if n < old:
            victims, note = self.choose_victims("confidential", [(v, "RUNNING") for v in running], old - n)
            if victims and not self.dry:
                gcloud(["compute", "instances", "stop", *victims, z, "--async"], self.cfg)
            self.conf.size = old - len(victims)
            removed = f"stopped idle by name: {', '.join(victims)}" if victims else ""
            return "; ".join(x for x in (removed, note) if x)
        return ""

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
            if new != old:
                try:
                    detail = (self.apply_conf if pool is self.conf else self.apply_public)(new)
                except Exception as e:
                    self.log("error", pool.name, f"apply {old} -> {new} failed: {e}")
                    detail, kind = None, None          # the error line says it; nothing changed
                if detail:
                    reason = f"{reason}; {detail}"
                if pool.size == old and new < old:      # nothing could be removed safely
                    kind = "hold"
                new = pool.size
            plan[pool.name] = new
            if kind:
                self.log(kind, pool.name, reason, queue_depth=q[pool.name], old_size=old, new_size=new,
                         busy=counts[pool.name]["busy"], desired=desired)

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
        claim_pidfile()
        try:
            return self._loop()
        finally:
            release_pidfile()

    def _loop(self) -> int:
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
