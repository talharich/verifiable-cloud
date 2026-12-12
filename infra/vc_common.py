"""Shared helpers for Part 3 scripts (infra/, dashboard/, bench/).

- load_env(): reads infra/.env (falls back to infra/.env.example for non-secret defaults).
- Redis helpers that follow the shared contracts: queues q:<pool>, heartbeats worker:<id>.
- A tiny live status line / progress bar so long waits never look stuck.

Never prints secret values.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INFRA = REPO / "infra"
ENV_FILE = INFRA / ".env"
ENV_EXAMPLE = INFRA / ".env.example"

POOLS = ("private", "confidential", "public")
SECRET_KEYS = {"TS_AUTHKEY", "REDIS_PASSWORD", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD", "GHCR_READ_TOKEN"}


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def load_env() -> dict[str, str]:
    """Defaults from .env.example (secrets there are blank), then infra/.env, then the real environment."""
    cfg = _parse_env_file(ENV_EXAMPLE)
    cfg.update({k: v for k, v in _parse_env_file(ENV_FILE).items()})
    for k in list(cfg):
        if k in os.environ:
            cfg[k] = os.environ[k]
    for k in ("REDIS_URL", "REDIS_HOST", "CONTROL_API", "CONTROL_DB", "BANK_DB", "VC_VERIFY", "EVENTS_DB"):
        if k in os.environ:
            cfg[k] = os.environ[k]
    return cfg


def env_int(cfg: dict, key: str, default: int) -> int:
    try:
        return int(cfg.get(key) or default)
    except ValueError:
        return default


def vcpus_of(machine_type: str) -> int:
    """e2-standard-4 -> 4, c2d-standard-4 -> 4. Predefined GCP types end in their vCPU count."""
    try:
        return int(machine_type.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        raise SystemExit(f"cannot read vCPU count from machine type {machine_type!r}")


# ---------------------------------------------------------------- Redis (contracts 2 and 4)

def redis_url(cfg: dict) -> str:
    if cfg.get("REDIS_URL"):
        return cfg["REDIS_URL"]
    host = cfg.get("REDIS_HOST") or "127.0.0.1"
    pw = cfg.get("REDIS_PASSWORD") or ""
    auth = f":{pw}@" if pw else ""
    return f"redis://{auth}{host}:6379/0"


def get_redis(cfg: dict, timeout: float = 3.0):
    import redis  # imported lazily so modules that don't need Redis still load

    return redis.Redis.from_url(redis_url(cfg), socket_timeout=timeout, socket_connect_timeout=timeout,
                                decode_responses=True)


def queue_depths(r) -> dict[str, int]:
    pipe = r.pipeline()
    for p in POOLS:
        pipe.llen(f"q:{p}")
    return dict(zip(POOLS, pipe.execute()))


def heartbeats(r) -> list[dict]:
    """All live worker:<id> heartbeats (contract 4). Expired workers are simply absent."""
    keys = list(r.scan_iter(match="worker:*", count=500))
    if not keys:
        return []
    out = []
    for k, raw in zip(keys, r.mget(keys)):
        if raw is None:
            continue
        try:
            hb = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(hb, dict):
            hb.setdefault("worker_id", k.split(":", 1)[1])
            out.append(hb)
    return out


def pool_counts(hbs: list[dict]) -> dict[str, dict[str, int]]:
    c = {p: {"alive": 0, "busy": 0} for p in POOLS}
    for hb in hbs:
        p = hb.get("pool")
        if p in c:
            c[p]["alive"] += 1
            if hb.get("state") == "busy":
                c[p]["busy"] += 1
    return c


# ---------------------------------------------------------------- gcloud

def gcloud(args: list[str], cfg: dict, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    if not shutil.which("gcloud"):
        raise SystemExit("gcloud is not installed or not on PATH")
    cmd = ["gcloud", *args, f"--project={cfg['PROJECT_ID']}", "--quiet"]
    p = subprocess.run(cmd, text=True, capture_output=capture)
    if check and p.returncode != 0:
        raise RuntimeError(f"gcloud {' '.join(args[:4])} ... failed: {(p.stderr or '').strip()[-400:]}")
    return p


# ---------------------------------------------------------------- live status line

class Status:
    """One-line live status:  [#####-----] 01:23 / 15:00  waiting for heartbeat (VM RUNNING)

    The bar fills with elapsed time vs. the timeout, so you can always see it is moving.
    """

    def __init__(self, timeout_s: float, label: str = ""):
        self.t0 = time.monotonic()
        self.timeout = timeout_s
        self.label = label
        self.tty = sys.stdout.isatty()
        self._last_plain = 0.0

    @staticmethod
    def _mmss(s: float) -> str:
        s = int(s)
        return f"{s // 60:02d}:{s % 60:02d}"

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def update(self, msg: str) -> None:
        el = self.elapsed()
        frac = min(1.0, el / self.timeout) if self.timeout else 0.0
        width = 24
        fill = int(frac * width)
        line = f"[{'#' * fill}{'-' * (width - fill)}] {self._mmss(el)} / {self._mmss(self.timeout)}  {self.label}{msg}"
        if self.tty:
            cols = shutil.get_terminal_size((120, 20)).columns
            sys.stdout.write("\r" + line[: cols - 1].ljust(cols - 1))
            sys.stdout.flush()
        elif el - self._last_plain >= 10 or self._last_plain == 0:  # logs: one line every 10 s
            self._last_plain = el or 0.001
            print(line, flush=True)

    def done(self, msg: str) -> None:
        if self.tty:
            sys.stdout.write("\n")
        print(f"{self._mmss(self.elapsed())}  {msg}", flush=True)


def ceil_div(a: int, b: int) -> int:
    return math.ceil(a / b) if b > 0 else 0
