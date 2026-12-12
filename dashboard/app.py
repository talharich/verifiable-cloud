"""verifiable-cloud live dashboard (Part 3).   .venv/bin/streamlit run dashboard/app.py  -> localhost:8501

All reads go through dashboard/data.py. A section whose data source doesn't exist yet says whose
component it is waiting for; it never shows made-up rows. Live sections refresh every 2 s.
"""
from __future__ import annotations

import time

import altair as alt
import pandas as pd
import streamlit as st

import data

st.set_page_config(page_title="verifiable-cloud", layout="wide")
POOL_COLORS = alt.Scale(domain=["private", "confidential", "public"], range=["#2f6fb3", "#8a4fbf", "#d9822b"])

if "t0" not in st.session_state:
    st.session_state.t0 = time.time()
    st.session_state.live = []  # live samples taken by this page (used when the autoscaler isn't recording)

st.title("verifiable-cloud")
st.caption("Distributed zero-knowledge proof engine: private, confidential and public pools. "
           "Worker ids starting with `stub-` are plumbing-test workers that prove nothing.")


def local_time(ts: pd.Series) -> pd.Series:
    """Unix seconds -> this machine's local time (naive, so charts and tables show local clock)."""
    tz = time.strftime("%z")
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(f"{tz[:3]}:{tz[3:]}").dt.tz_localize(None)


def waiting(src: data.Source) -> None:
    st.info(src.waiting)


@st.fragment(run_every="2s")
def live_panel() -> None:
    dm = data.worker_dev_mode()
    if dm.ok and dm.data:
        st.error("DEV MODE: the private workers run with RISC0_DEV_MODE=1. Their proofs are FAKE: "
                 "every job below proves nothing, and none of its numbers are results.")
    s = data.live_state()
    if not s.ok:
        waiting(s)
        return
    q, ws = s.data["queues"], s.data["workers"]
    st.session_state.live.append({"ts": s.data["ts"], **{f"q_{p}": q[p] for p in data.POOLS},
                                  **{f"w_{p}": sum(1 for w in ws if w.get("pool") == p) for p in data.POOLS}})
    st.session_state.live = st.session_state.live[-900:]  # ~30 min at 2 s

    cols = st.columns(3)
    for c, p in zip(cols, data.POOLS):
        alive = [w for w in ws if w.get("pool") == p]
        busy = sum(1 for w in alive if w.get("state") == "busy")
        c.metric(f"{p} pool", f"{len(alive)} workers", f"{busy} busy, {q[p]} queued", delta_color="off")

    st.subheader("Workers vs queue depth (elasticity)")
    window = 30 * 60
    rec = data.pool_samples(window)
    if rec.ok:
        df = pd.DataFrame(rec.data)
        df["time"] = local_time(df["ts"])
        long = pd.concat([
            df.assign(series="workers (heartbeats)", value=df["workers_alive"]),
            df.assign(series="VMs requested", value=df["target_size"]),
            df.assign(series="queue depth", value=df["queue_depth"]),
        ])
        src_note = "recorded by the autoscaler every 10 s" + (" (DRY-RUN: VM sizes are simulated)" if df["dry_run"].iloc[-1] else "")
    else:
        df = pd.DataFrame(st.session_state.live)
        df["time"] = local_time(df["ts"])
        long = pd.concat([
            pd.DataFrame({"time": df["time"], "pool": p, "series": s_name, "value": df[f"{k}_{p}"]})
            for p in data.POOLS for k, s_name in (("w", "workers (heartbeats)"), ("q", "queue depth"))
        ])
        src_note = "sampled live by this page (autoscaler not recording)"
    chart = (alt.Chart(long).mark_line(interpolate="step-after").encode(
        x=alt.X("time:T", title=None),
        y=alt.Y("value:Q", title=None),
        color=alt.Color("series:N", title=None, scale=alt.Scale(
            domain=["workers (heartbeats)", "VMs requested", "queue depth"], range=["#2f6fb3", "#9aa5b1", "#d9822b"])),
        strokeDash=alt.condition(alt.datum.series == "VMs requested", alt.value([4, 3]), alt.value([1, 0])),
    ).properties(height=170).facet(column=alt.Column("pool:N", title=None, sort=list(data.POOLS)))
        .resolve_scale(y="independent"))
    st.altair_chart(chart, width="stretch")
    st.caption(src_note)

    with st.expander(f"Live workers ({len(ws)})", expanded=False):
        if ws:
            st.dataframe(pd.DataFrame(ws)[["worker_id", "pool", "state", "task_id"]].sort_values(["pool", "worker_id"]),
                         hide_index=True, width="stretch")
        else:
            st.write("No live heartbeats.")


@st.fragment(run_every="2s")
def jobs_panel() -> None:
    st.subheader("Jobs")
    j = data.jobs()
    if not j.ok:
        waiting(j)
        return
    df = pd.DataFrame(j.data)
    df.insert(1, "submitted", local_time(df.pop("created_at")).dt.strftime("%H:%M:%S"))
    if df["error"].isna().all():
        df = df.drop(columns=["error"])
    st.dataframe(df, hide_index=True, width="stretch")
    st.caption("Proof time = submitted to finished. Cost = Eisha's metering: task seconds x the pool's hourly "
               "rate in control/config.yaml.")


@st.fragment(run_every="2s")
def side_panels() -> None:
    left, right = st.columns(2)
    with left:
        st.subheader("Placement log")
        p = data.placement_log()
        if p.ok:
            df = pd.DataFrame(p.data)
            df.insert(0, "time", local_time(df.pop("ts")).dt.strftime("%H:%M:%S"))
            st.dataframe(df[["time", "message"]], hide_index=True, width="stretch", height=260)
        else:
            waiting(p)
        st.subheader("Autoscaler decisions")
        e = data.scaling_events()
        if e.ok:
            df = pd.DataFrame(e.data)
            if "ts" in df.columns:
                df.insert(0, "time", local_time(df["ts"]).dt.strftime("%H:%M:%S"))
            for c in ("queue", "old_size", "new_size"):
                if c in df.columns:
                    df[c] = df[c].astype("Int64")
            keep = [c for c in ("time", "pool", "decision", "queue", "old_size", "new_size", "message") if c in df.columns]
            st.dataframe(df[keep or df.columns], hide_index=True, width="stretch", height=260)
        else:
            waiting(e)
        if e.extra.get("outbox"):
            st.warning(f"{e.extra['outbox']} autoscaler event(s) waiting in the local outbox: control API unreachable.")
    with right:
        st.subheader("Session cost")
        c = data.session_cost(st.session_state.t0)
        if c.ok:
            st.metric(f"{c.data['n']} jobs ({c.extra['scope']})", f"${c.data['c']:.4f}")
        else:
            waiting(c)
        st.subheader("DemoBank")
        b = data.bank_decisions()
        if b.ok:
            df = pd.DataFrame(b.data)
            df.insert(0, "time", local_time(df.pop("at")).dt.strftime("%H:%M:%S"))
            df["result"] = df.pop("accepted").map({1: "ACCEPTED", 0: "REFUSED"})
            df["action_hash"] = df["action_hash"].fillna("").str[:12]
            st.dataframe(df[["time", "result", "http_status", "reason", "from_acc", "to_acc", "amount_pkr", "nonce", "action_hash"]],
                         hide_index=True, width="stretch", height=260)
        else:
            waiting(b)


live_panel()
jobs_panel()
side_panels()
