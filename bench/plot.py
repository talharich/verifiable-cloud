#!/usr/bin/env python3
"""Build Part 3's graphs ONLY from the raw CSVs in bench/results/ (rows with worker_kind = real).

  .venv/bin/python bench/plot.py      -> bench/results/graphs/*.png + a printed summary

  e1_scaling.csv        -> e1_proof_time.png (median of runs vs workers), e1_speedup.png (median 1-worker / median N)
  e4_burst_samples.csv  -> e4_run<k>.png (queue depth, workers, VMs requested over time, one per run)
  e4_burst_summary.csv  -> printed medians: cold start, all done, back to zero
  boot_time.csv         -> printed median seconds to ready per machine type / image
A missing CSV is reported, never filled in.
"""
from __future__ import annotations

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
GRAPHS = RESULTS / "graphs"
INK, MUTED, GRID = "#1f2933", "#616e7c", "#e4e7eb"
BLUE, ORANGE, GREY = "#2f6fb3", "#d9822b", "#9aa5b1"


def load(name: str) -> pd.DataFrame | None:
    p = RESULTS / name
    if not p.exists():
        print(f"- {name}: not there yet (run the experiment first)")
        return None
    df = pd.read_csv(p)
    if "worker_kind" not in df.columns:
        print(f"- {name}: no worker_kind column, skipped")
        return None
    n_all = len(df)
    df = df[df["worker_kind"] == "real"]
    if n_all != len(df):
        print(f"- {name}: ignored {n_all - len(df)} non-real row(s)")
    if df.empty:
        print(f"- {name}: no real rows")
        return None
    return df


def style(ax, title, xlabel, ylabel, note):
    ax.set_title(title, loc="left", color=INK, fontsize=12)
    ax.set_xlabel(xlabel, color=MUTED)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=MUTED)
    ax.figure.text(0.01, 0.01, note, fontsize=8, color=MUTED)


def e1() -> None:
    df = load("e1_scaling.csv")
    if df is None:
        return
    df = df[df["status"].isin(["done", "ok", "finished", "succeeded", "success"])]
    g = df.groupby("workers").agg(median_wall_s=("wall_s", "median"), runs=("wall_s", "size")).reset_index()
    print("E1 median wall time per worker count:\n" + g.to_string(index=False))
    meta = f"{df['machine_type'].iloc[0]}, {df['region'].iloc[0]}, {df['date'].min()[:10]}..{df['date'].max()[:10]}; median of {int(g['runs'].min())}-{int(g['runs'].max())} runs"

    fig, ax = plt.subplots(figsize=(6.4, 4))
    ax.plot(g["workers"], g["median_wall_s"] / 60, marker="o", color=BLUE, linewidth=2)
    for x, y in zip(g["workers"], g["median_wall_s"] / 60):
        ax.annotate(f"{y:.1f}", (x, y), textcoords="offset points", xytext=(0, 7), ha="center", color=INK, fontsize=9)
    ax.set_xticks(g["workers"])
    ax.set_ylim(bottom=0)
    style(ax, "E1: proof time of one 32-segment job", "public workers", "minutes (median)", meta)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(GRAPHS / "e1_proof_time.png", dpi=160)
    plt.close(fig)

    if 1 in set(g["workers"]):
        base = g.loc[g["workers"] == 1, "median_wall_s"].iloc[0]
        fig, ax = plt.subplots(figsize=(6.4, 4))
        ax.plot(g["workers"], g["workers"], linestyle="--", color=GREY, linewidth=1.2, label="ideal (linear)")
        ax.plot(g["workers"], base / g["median_wall_s"], marker="o", color=BLUE, linewidth=2, label="measured")
        ax.set_xticks(g["workers"])
        ax.legend(frameon=False, labelcolor=INK)
        style(ax, "E1: speedup vs 1 worker", "public workers", "speedup (x)", meta)
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        fig.savefig(GRAPHS / "e1_speedup.png", dpi=160)
        plt.close(fig)
    else:
        print("- E1 speedup: no 1-worker rows, skipped")


def e4() -> None:
    s = load("e4_burst_samples.csv")
    if s is not None:
        for run, d in s.groupby("run"):
            fig, ax = plt.subplots(figsize=(8, 4))
            ax.step(d["t_s"] / 60, d["q_public"], where="post", color=ORANGE, linewidth=2, label="public queue depth")
            ax.step(d["t_s"] / 60, d["workers_public"], where="post", color=BLUE, linewidth=2, label="public workers (heartbeats)")
            ax.step(d["t_s"] / 60, d["vms_requested_public"], where="post", color=GREY, linestyle="--", linewidth=1.2,
                    label="VMs requested")
            ax.set_ylim(bottom=0)
            ax.legend(frameon=False, labelcolor=INK)
            style(ax, f"E4: burst of {int(d['jobs_total'].iloc[0])} jobs, run {run}", "minutes since burst", "count",
                  f"{d['machine_type'].iloc[0]}, {d['region'].iloc[0]}, {str(d['date'].iloc[0])[:10]}; sampled every 2 s")
            fig.tight_layout(rect=(0, 0.04, 1, 1))
            fig.savefig(GRAPHS / f"e4_run{run}.png", dpi=160)
            plt.close(fig)
    m = load("e4_burst_summary.csv")
    if m is not None:
        cols = ["first_public_worker_s", "all_done_s", "back_to_zero_s"]
        print(f"E4 medians over {len(m)} run(s):\n" + m[cols].median().to_string())


def boot() -> None:
    b = load("boot_time.csv")
    if b is not None:
        print("Boot to ready (median seconds):\n" +
              b.groupby(["machine_type", "image_tag"])["seconds_to_ready"].agg(["median", "size"]).to_string())


if __name__ == "__main__":
    GRAPHS.mkdir(parents=True, exist_ok=True)
    e1()
    e4()
    boot()
    print(f"graphs in {GRAPHS}")
    sys.exit(0)
