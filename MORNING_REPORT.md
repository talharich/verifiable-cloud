# Morning report: Part 1 overnight (branch `part1-overnight`, not pushed)

_Last updated: 2026-12-08 02:23 PKT, in progress. This file is updated after every task._

Machine: WSL2 Ubuntu on Windows laptop, 12 CPU threads, 7.6 GB RAM for WSL (+2 GB swap), no GPU.
Chrome was open on Windows during Day 1 runs 1 to 3 and the start of run 4; you closed it at about
02:15, so everything after that ran with Chrome closed. Toolchain: cargo-risczero / r0vm / risc0-zkvm **3.1.0**.
Rule kept all night: never two heavy jobs (real proving or a big cargo build) at the same time.

## 1. Done

| Task | Status | What works |
|---|---|---|
| 1. Day 1 finish | **done** | All 4 real runs at po2 19 succeeded (2, 8, 16, 32 chunks). Table in section 2. Commit `b974191` |
| 2. split, prove, merge | **done, works on real proofs** | 4 chunks proven separately, lifted, joined as a tree, verified. Final proof 218.1 KB vs 1047.7 KB unmerged. Section 2 |
| 3. vc-worker | **dev e2e passes**; real e2e running | `worker/tests/e2e.sh`: one job through Redis (execute, 4 proves, join tree, finalize) against the mock control plane; vc-verify VALID; encrypted input + segments at rest; heartbeat; SIGTERM exit 0 + heartbeat removed. Failure paths checked: wrong key, missing key, unknown kind, unknown program, path escape → each reports status "error". Decisions 5 to 7 applied |
| 4. vc-verify + programs.json | **done** | Real receipt → VALID (exit 0); one flipped byte → INVALID (exit 1); right receipt + wrong image ID → INVALID (claim digest mismatch). Decoded output of an invalid receipt is labelled "UNVERIFIED". `--json` for the bank. Decodes hash_loop and the agreed safety journal. `worker/scripts/make_programs_json.sh` writes `guests/programs.json` |
| 5. fixed-point model | **done** | `guests/fixedlin`: no_std Q16.16, dot + bias + threshold, weights from input. 7 hand-computed maths tests pass; builds for the zkVM target. Commit `4981cae` |
| 6. DemoBank | logic + HTTP done | 16 tests pass in `demo/.venv` (logic + FastAPI TestClient, stub verifier = plumbing). 2 real-receipt tests wait for a real receipt |
| 7. Dockerfile | written, not built | per your answer: Docker skipped tonight |
| Decision 4: canonical JSON | **done** | `demo/common/canonical.py` + Rust `guests/canonical` (vc-canonical). Cross test: identical bytes and sha256 on 4 tricky actions (Urdu/emoji, every escape, 64-bit edges, nesting); both reject floats |
| Contracts | **done** | Additions 5 to 7 appended to `docs/contracts.md` under "Additions (Day 1 night, pending Eisha's OK)"; existing text untouched (git diff: 11 lines added, 0 removed) |
| A. DemoBank FastAPI | **done** | `demo/bank/app.py` (`create_app` factory), canonical.py hashing, journal = agreed 264-byte layout |
| B. agent_safety guest | code written | policy checks + journal + marked classifier TODO; 11-case dev-mode harness. Build waits for the prover |
| C. worker/README.md | **done** | run, env vars, Redis keys, blob paths and formats, encryption format, tools, tests |
| D. segment-size preview | not started | lowest priority, only if idle |

## 2. Real numbers

### Day 1: hash loop, real proofs (one machine, `default_prover`, composite receipt)

All at chunk size po2 19 (2^19 cycles per chunk), because po2 20 ran out of memory here.
Source: `bench/results/day1_hashloop.csv` (rows with mode = real). Proving uses the prebuilt `r0vm` 3.1.0.

| Loops | Chunks | Total cycles | Useful cycles | Proof time | Check time | Proof size | Peak RAM |
|---|---|---|---|---|---|---|---|
| 200 | 2 | 1,048,576 | 886,958 | 285.42 s | 36.12 ms | 524.0 KB | 4707 MB |
| 800 | 8 | 3,932,160 | 3,526,958 | 1018.04 s | 138.70 ms | 2083.1 KB | 4712 MB |
| 1700 | 16 | 8,126,464 | 7,486,958 | 2008.27 s | 270.20 ms | 4177.8 KB | 4721 MB |
| 3500 | 32 | 16,777,216 | 15,406,958 | 3853.39 s | 544.68 ms | 8379.1 KB | 4721 MB |

In plain words:
- **Peak RAM stays at about 4.7 GB no matter how many chunks.** The prover handles one chunk at a time, so RAM depends on chunk size (po2), not on job length.
- **Proof time grows roughly in line with chunks**, about 120 to 140 s per chunk on this laptop (computed from the rows above).
- **Proof size grows in line with chunks** (about 260 KB per chunk) because `default_prover` returns a composite receipt (one proof per chunk). Task 2 merges them into one.
- **For VM sizing (run closest to 8 chunks): 800 loops, 8 chunks, proof time 1018.04 s, peak RAM 4712 MB at po2 19.** At po2 20 one chunk needed more than the 7.6 GB available (killed at about 7 GB resident), so VMs proving at the contract default of 20 need clearly more than 8 GB.
- Runs 1 to 3 ran with Chrome open; run 4 started with Chrome open and finished after you closed it.

### Task 2: split, prove, lift, join, verify (one machine, real proofs): **it works**

Hash loop, 400 loops, chunk size po2 19 → 4 chunks. Program: `worker/src/bin/split_prove_merge.rs`.
Every segment and every receipt was turned into bytes and back (bincode) between steps, as it would
be when sent between machines. The final receipt is a real **succinct** receipt and
`Receipt::verify(image_id)` passed. Same final hash as the dev run (`d2115d6a…`).
Source: `bench/results/split_merge_steps.csv` (rows with mode = real); log `bench/results/logs/task2_split_merge_real.log`.

| Step | Item | Time | Output size |
|---|---|---|---|
| execute (cut into chunks) | all 4 | 0.05 s | 175,984 B of segments in total |
| prove chunk | 0 | 96.44 s | 268,118 B |
| prove chunk | 1 | 97.57 s | 268,118 B |
| prove chunk | 2 | 97.60 s | 268,118 B |
| prove chunk | 3 (last, journal attached) | 99.33 s | 268,278 B |
| lift | 0 | 18.90 s | 223,154 B |
| lift | 1 | 20.50 s | 223,154 B |
| lift | 2 | 18.97 s | 223,154 B |
| lift | 3 | 19.00 s | 223,206 B |
| join level 1 | 0 + 1 | 18.58 s | |
| join level 1 | 2 + 3 | 18.34 s | |
| join level 2 | 0-1 + 2-3 | 18.39 s | |
| wrap with journal + verify | final | 0.015 s | 223,382 B |
| **total (one machine, one step at a time)** | | **523.70 s** | |

Peak RAM 4712 MB (getrusage; `/usr/bin/time` agrees: 4,825,408 KB = 4712 MB).

**Final proof size vs the unmerged Day 1 proof, same job** (400 loops, po2 19, 4 chunks). I ran the
Day 1 host once more on exactly this job for a fair comparison (row `real,400,…` in `day1_hashloop.csv`):

| Way of proving | Proof time | Proof size | Check time | Peak RAM |
|---|---|---|---|---|
| Day 1 `default_prover` (composite, one proof per chunk) | 463.64 s | 1047.7 KB | 68.16 ms | 4711 MB |
| Task 2 split → prove → lift → join (succinct, one proof) | 523.70 s | 218.1 KB | 15 ms (verify inside finalize) | 4712 MB |

In plain words: merging works with public APIs, and the merged proof is **about 4.8 times smaller**
and stays the same size however many chunks there are (one lift/join output was about 223 KB
throughout). The price on one machine is lift + join time: 77.4 s of lifts + 55.3 s of joins
(about 25% on top of the 390.9 s of chunk proving). On the cloud, the 4 chunk proofs and lifts can
run in parallel on different workers, and each join level runs in parallel too. Not measured yet;
needs the cloud machines.

How it works with the installed version (no hacks): risc0-zkvm 3.1.0 with feature `prove` exposes
`ExecutorImpl::run_with_callback` (segments), `get_prover_server(..)` → `ProverServer::{prove_segment, lift, join}`.
The library's own `composite_to_succinct` is lift every segment + join them in order; this does the
same as a tree. One detail copied from the library's `prove_session`: before lifting the **last**
segment, its claim's output field is filled with the journal digest. The code checks that the
filled-in value hashes to the exact digest the proof already commits to, so nothing proven changes.
Caveat: Task 2 proves **in-process** (prover compiled here); Day 1 used the prebuilt `r0vm`
binary, so the two time columns are close but not a perfectly controlled comparison.

## 3. Blockers / failed

- **Day 1 at chunk size po2 20 does not fit in this machine's RAM.** Run 1 (200 loops, 1 chunk) was killed by the kernel out-of-memory killer after 398 s (r0vm at about 7 GB resident; WSL has 7.6 GB). All real Day 1 rows are therefore at **po2 19**. Log: `bench/results/real_run_po2_20.log`. Note: the contract default po2 is 20, so a cloud VM proving at 20 needs clearly more than 8 GB.
- Bootstrapping pip with get-pip.py was blocked by the permission system before you installed python3-pip; resolved by your install.

## 4. Needs your decision

- **Safety journal binds only `policy_version`, not the policy contents.** A prover could pass a looser policy with the same version number. Options: commit a policy hash, or have the bank map version to an expected policy. I did not change the agreed layout.
- **The DemoBank certified model hash must stay empty until the classifier exists.** The guest's model_hash is just sha256 of the model bytes it was given; no classifier runs on them yet.

## 5. Check it in 2 minutes

_filled in at the end_
