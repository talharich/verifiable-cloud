"""Verifier page: check a receipt with Part 1's vc-verify CLI.

Takes ONLY a receipt (a public proof). It never asks for, receives or shows the secret input.
Runs:  vc-verify <receipt> --program <name> --programs guests/programs.json --json
RISC0_DEV_MODE is removed from the subprocess environment, so dev-mode (fake) receipts show INVALID.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data  # noqa: E402

st.set_page_config(page_title="Verify a receipt", layout="centered")
st.title("Verify a receipt")
st.success("This page only takes the **receipt**: a public proof plus its public output. "
           "It never asks for, receives or shows the secret input, the model or the policy file.")

vc = data.vc_verify_path()
progs = data.programs()
if not vc:
    st.error("vc-verify is not available on this machine, so nothing can be verified here yet. "
             "Build it (Part 1): `cd worker && cargo build --release --bin vc-verify`, "
             "or set VC_VERIFY=/path/to/vc-verify in infra/.env.")
if not progs:
    st.error(f"No programs found in {data.programs_json()} (Part 1 writes it with worker/scripts/make_programs_json.sh).")

program = st.selectbox("Program the receipt claims to be from", progs or ["(none)"],
                       index=progs.index("agent_safety_check") if "agent_safety_check" in progs else 0)
src = st.radio("Receipt", ["Upload a receipt file", "Pick a finished job"], horizontal=True)

receipt: bytes | None = None
label = ""
if src == "Upload a receipt file":
    up = st.file_uploader("receipt.bin (bincode risc0 Receipt)", type=None, accept_multiple_files=False)
    if up is not None:
        receipt, label = up.getvalue(), up.name
else:
    ids = data.done_job_ids()
    if ids:
        job = st.selectbox("Finished job", ids)
    else:
        st.info(data.WAIT_EISHA + ": no finished jobs to pick. You can still type a job id.")
        job = st.text_input("Job id")
    if job and st.button("Fetch receipt from the control API"):
        r = data.fetch_receipt(job)
        if r.ok:
            st.session_state.fetched = (r.data, f"job {job}")
        else:
            st.warning(r.waiting)
    if "fetched" in st.session_state:
        receipt, label = st.session_state.fetched

if receipt is not None and vc and progs:
    with tempfile.NamedTemporaryFile(suffix=".receipt", delete=False) as f:
        f.write(receipt)
        path = f.name
    env = {k: v for k, v in os.environ.items() if k != "RISC0_DEV_MODE"}
    try:
        p = subprocess.run([str(vc), path, "--program", program, "--programs", str(data.programs_json()), "--json"],
                           capture_output=True, text=True, timeout=120, env=env)
    finally:
        os.unlink(path)
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        out = {"valid": False, "error": (p.stderr or p.stdout or "no output").strip()[-500:]}

    if out.get("valid"):
        st.markdown(f"<div style='font-size:64px;font-weight:700;color:#1a7f37'>VALID</div>", unsafe_allow_html=True)
        st.write(f"{label}: a real proof that program **{program}** (image ID `{out.get('image_id', '')[:16]}…`) "
                 f"produced the output below. Receipt kind: {out.get('receipt_kind', '?')}.")
    else:
        st.markdown(f"<div style='font-size:64px;font-weight:700;color:#cf222e'>INVALID</div>", unsafe_allow_html=True)
        st.write(f"{label}: reason: {out.get('error', 'verification failed')}")
        if "FAKE" in str(out.get("receipt_kind", "")):
            st.warning("This is a dev-mode (fake) receipt: it proves nothing.")

    o = out.get("output")
    if program == "agent_safety_check" and isinstance(o, dict) and "action_hash" in o:
        tag = "" if out.get("valid") else "  (UNVERIFIED: do not trust)"
        st.subheader("Decoded journal" + tag)
        st.markdown(
            f"- action hash `{o['action_hash'][:12]}…`\n"
            f"- certified safety model `{o.get('model_hash', '')[:12]}…`\n"
            f"- policy `{o.get('policy_hash', '')[:12]}…`, version {o.get('policy_version')}\n"
            f"- verdict: **{'approved' if o.get('approve') or o.get('verdict') == 1 else o.get('verdict')}**")
    if o is not None:
        with st.expander("Raw decoded output"):
            st.json(o)
    if out.get("journal_hex"):
        with st.expander("Journal bytes (hex)"):
            st.code(out["journal_hex"], wrap_lines=True)
