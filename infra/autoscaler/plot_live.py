#!/usr/bin/env python3
"""Plot the LIVE STUB elasticity test from infra/results/autoscale_live_stub.csv ONLY -> .png next to it.

Four panels on one shared time axis (minutes since the stub tasks were pushed = first row with a queue):
  1. tasks waiting in q:public / q:confidential
  2. public pool: VMs asked for (MIG target), VMs RUNNING, workers with a live heartbeat
  3. confidential pool: VM running (1/0), worker with a live heartbeat
  4. vCPUs held by cloud VMs, with the 28-vCPU limit
Vertical lines = autoscaler scale decisions taken from the CSV's autoscaler_last_decision column
(solid = scale up / start, dashed = scale down / stop). STUB / plumbing only, not real proofs.

  .venv/bin/python infra/autoscaler/plot_live.py [--csv PATH] [--out PATH]
"""
import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import INFRA  # noqa: E402

BLUE, ORANGE, AQUA, GRAY, INK, INK2 = "#257de0", "#f47230", "#00b894", "#8a8a8a", "#191919", "#666666"
TITLE = "STUB elasticity test (plumbing, not real proofs)"
DEC = re.compile(r"^(\d\d:\d\d:\d\d) scale (public|confidential)\b.*?\((?:queue \d+, )?(\d+) -> (\d+)\)")

ap = argparse.ArgumentParser()
ap.add_argument("--csv", default=str(INFRA / "results" / "autoscale_live_stub.csv"))
ap.add_argument("--out", default=None)
a = ap.parse_args()
src = Path(a.csv)
out = Path(a.out) if a.out else src.with_suffix(".png")
df = pd.read_csv(src, comment="#")
df["wall"] = pd.to_datetime(df["wall_time"])
pushed = df[(df["public_queue"] > 0) | (df["conf_queue"] > 0)]
t_push = pushed["wall"].iloc[0] if len(pushed) else df["wall"].iloc[0]
df["m"] = (df["wall"] - t_push).dt.total_seconds() / 60
df["conf_vm_on"] = df["conf_vm_state"].fillna("").str.contains("RUNNING|STAGING|PROVISIONING").astype(int)
df.loc[df["conf_vm_state"].isna(), "conf_vm_on"] = None

# scale decisions: each distinct decision line, timed by its own HH:MM:SS on the row's date
decisions = []
for line in df["autoscaler_last_decision"].dropna().drop_duplicates():
    m = DEC.match(line)
    if not m:
        continue
    day = df["wall"].iloc[0].date()
    t = datetime.combine(day, datetime.strptime(m.group(1), "%H:%M:%S").time())
    decisions.append(((pd.Timestamp(t) - t_push).total_seconds() / 60, m.group(2), int(m.group(3)), int(m.group(4))))

plt.rcParams.update({"font.size": 9, "axes.edgecolor": "#cccccc", "axes.labelcolor": INK2,
                     "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False})
fig, axes = plt.subplots(4, 1, figsize=(13, 9.5), sharex=True, gridspec_kw={"height_ratios": [3, 3, 1.6, 2]})
kw = {"where": "post", "linewidth": 2}


ax = axes[0]
ax.step(df["m"], df["public_queue"], color=BLUE, label="public queue (q:public)", **kw)
ax.step(df["m"], df["conf_queue"], color=ORANGE, label="confidential queue (q:confidential)", **kw)
ax.set_ylabel("tasks waiting")
ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)

ax = axes[1]
ax.step(df["m"], df["public_vms_target"], color=GRAY, linestyle=(0, (4, 3)), label="VMs asked for (MIG target)", **kw)
ax.step(df["m"], df["public_vms_running"], color=AQUA, label="VMs RUNNING", **kw)
ax.step(df["m"], df["public_workers_ready"], color=BLUE, label="workers ready (heartbeat)", **kw)
ax.set_ylabel("public pool")
ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)

ax = axes[2]
ax.step(df["m"], df["conf_vm_on"], color=GRAY, linestyle=(0, (4, 3)), label="VM on (starting or RUNNING)", **kw)
ax.step(df["m"], df["conf_workers_ready"], color=ORANGE, label="worker ready (heartbeat)", **kw)
ax.set_ylabel("confidential")
ax.set_yticks([0, 1])
ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)

ax = axes[3]
ax.step(df["m"], df["total_vcpus"], color=BLUE, label="vCPUs held by cloud VMs", **kw)
ax.axhline(28, color=INK2, linewidth=1, linestyle=":")
ax.annotate("28-vCPU limit", (df["m"].iloc[0], 28), xytext=(2, 3), textcoords="offset points", fontsize=8, color=INK2)
ax.set_ylabel("vCPUs")
ax.set_ylim(0, 32)
ax.set_xlabel("minutes since the stub tasks were pushed")
ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)

for ax in axes:
    ax.grid(axis="y", color="#eeeeee", linewidth=0.8)
    ax.set_axisbelow(True)
    for m, pool, old, new in decisions:
        ax.axvline(m, color=INK2, linewidth=0.9, linestyle="-" if new > old else (0, (3, 2)), alpha=0.8)
last_m = None
for m, pool, old, new in sorted(decisions):
    dx = 12 if last_m is not None and m - last_m < 0.25 else 2   # nudge labels of near-simultaneous decisions
    last_m = m
    axes[0].annotate(f"{'up' if new > old else 'down'} {'public' if pool == 'public' else 'conf'} {old}\u2192{new}", (m, 1.0),
                     xycoords=("data", "axes fraction"), xytext=(dx, -2), textcoords="offset points",
                     rotation=90, va="top", fontsize=7.5, color=INK)

fig.suptitle(TITLE, fontsize=12, color=INK, x=0.01, ha="left")
fig.text(0.01, 0.955, f"Source: {src.name} ({len(df)} rows, one every 2 s). Stub workers sleep instead of proving; "
         "vertical lines = autoscaler scale decisions (solid up, dashed down).", fontsize=8, color=INK2)
fig.tight_layout(rect=(0, 0, 1, 0.95))
fig.savefig(out, dpi=150)
print(f"wrote {out} ({len(decisions)} scale decisions marked)")
