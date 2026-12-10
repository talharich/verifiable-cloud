# Morning report: Part 1 overnight (branch `part1-overnight`, not pushed)

_Last updated: 2026-12-09 (morning fixes, section 0). Overnight part last updated 2026-12-08 04:27 PKT. Nothing is running._

## 0. Morning fixes (2026-12-09)

| Fix | What changed | Checked by |
|---|---|---|
| Merge overhead | The overnight figure was wrong. Correct: 523.70 s merged vs 463.64 s unmerged for the same job = **about 13% more** (section 2, Task 2). | arithmetic on the two measured totals |
| Default `segment_po2` = **19** | Worker (`DEFAULT_SEGMENT_PO2`), `docs/contracts.md` addition 6, `worker/README.md`. Reason: a real prove at 20 did not fit in 7.6 GB; 19 peaks at about 4.7 GB. | worker rebuilt; `cargo test --release` passes; e2e (dev) passes. Default-when-missing path checked too: `e2e.sh dev 400 default` (field left out) gave **4 segments**, which is po2 19 (20 would give 2) |
| `policy_hash` in the safety journal | Journal is now (action_hash, model_hash, **policy_hash**, policy_version, verdict) = 392 bytes. policy_hash = sha256 of the canonical-JSON policy (same code as the action hash). The guest now reads the policy as JSON text, rejects unknown/missing fields, and hashes and applies the same parsed value. DemoBank checks it against `certified_policy_hash` in its config; `python3 demo/bank/bank_core.py policy-hash <file>` prints the value to certify. vc-verify decodes the new layout. New `docs/contracts.md` addition 8. New image ID `9343addf…` in programs.json (hash_loop's unchanged). | guest: **16 of 16 dev-mode cases pass** (dev mode = fake receipts, guest logic only), including: key order does not change policy_hash; a looser policy with the same version gives a different policy_hash; unknown field, missing field, non-JSON policy are rejected. Guest's policy_hash for the test policy (`0a444e7b…`) equals Python's, pinned in a bank test. Log `bench/results/logs/agent_safety_dev.log`. Later also **proven for real**, see "Real safety proof" below |
| DemoBank fails closed | While `certified_model_hash` **or** `certified_policy_hash` is empty, every transfer is refused with 403 as the very first check (before the receipt is even verified, malformed requests included). Shipped `config.json` has both empty. | **21 of 21 bank tests passed** at that point, now **27 of 27** (see below), new: fail-closed for empty model / empty policy / both (4 request kinds each, verifier never called, no money moves), HTTP fail-closed, shipped config is fail-closed, wrong policy hash 403, policy hash pinned to guest's |
| Commit hashes in this report | The hashes cited overnight no longer existed (history was rewritten); replaced with the real ones by matching commit subjects. | `git cat-file -t <hash>` |

### Real safety proof (2026-12-09, after the fixes above)

The agent_safety_check guest (rules part, **no classifier yet**) ran through the real worker with
**real proofs**: `worker/tests/e2e.sh real` with `PROGRAM=agent_safety_check`, pool `private`
(input and segment encrypted), `segment_po2` left out (default 19), one worker (I did not check whether Chrome was open on Windows; nothing else heavy ran in WSL).
Inputs: `demo/bank/tests/fixtures/` (allowed 5,000 PKR transfer, the test policy, placeholder model
bytes), turned into the guest's input file by the new `host write-input`.
Source: `bench/results/e2e_tasks.csv` rows with job `j_e2e_real_20261209-030240` (loops = n/a);
log `bench/results/logs/e2e_real_agent_safety.log`.

| Task | Time | Output |
|---|---|---|
| execute | 0.15 s | 1 segment, 262,144 total cycles, journal 392 B |
| prove chunk 0 (decrypt + prove + lift) | 130.03 s | `rcpt/0.bin` |
| finalize (wrap + verify) | 0.04 s | `receipt.bin`, 223,642 B, vc-verify **VALID**, kind succinct |
| **whole job, wall time** | **132.5 s** | |

Peak RAM: 2,403,164 KB (about 2347 MB) maximum resident set size from `/usr/bin/time -v` around the
whole e2e script (largest single process, which is the proving worker).
vc-verify decoded the real journal; action hash, model hash and policy hash all equal the Python ones
(`57daf19f…`, `3cc3e780…`, `0a444e7b…`), policy_version 3, verdict 1.

DemoBank with this real receipt (`RealSafetyReceiptTests`, 6 new tests, real vc-verify; certified
model hash = hash of the placeholder bytes **in the test only**, shipped config stays empty):
accepted once (200, balances move), replay 403, tampered amount 403, other certified policy 403,
other certified model 403, empty certified hashes 403 (fail closed), corrupted receipt 403.
**27 of 27 bank tests pass.**

Also added: `e2e.sh` takes `PROGRAM`/`INPUT_FILE`/`EXPECT` and `po2=default`; the e2e and the
safety README document it. Dev-mode e2e runs this morning (rows `mode=dev`): hash loop with po2 left
out, hash loop with po2 19, safety guest (dev).

Rerun this morning: real Task 2 receipt still `VALID` with the rebuilt vc-verify; canonical JSON cross test OK; worker e2e dev PASS (rows `mode=dev` appended to `bench/results/e2e_tasks.csv`). No real proving was rerun, so every real number below is unchanged from the overnight runs.

Machine: WSL2 Ubuntu on Windows laptop, 12 CPU threads, 7.6 GB RAM for WSL (+2 GB swap), no GPU.
Chrome was open on Windows during Day 1 runs 1 to 3 and the start of run 4; you closed it at about
02:15, so everything after that ran with Chrome closed. Toolchain: cargo-risczero / r0vm / risc0-zkvm **3.1.0**.
Rule kept all night: never two heavy jobs (real proving or a big cargo build) at the same time.

## 1. Done

| Task | Status | What works |
|---|---|---|
| 1. Day 1 finish | **done** | All 4 real runs at po2 19 succeeded (2, 8, 16, 32 chunks). Table in section 2. Commit `30c8454` |
| 2. split, prove, merge | **done, works on real proofs** | 4 chunks proven separately, lifted, joined as a tree, verified. Final proof 218.1 KB vs 1047.7 KB unmerged. Section 2. Commit `1160189` |
| 3. vc-worker | **done, real e2e passes** | `worker/tests/e2e.sh`: one hash-loop job through Redis (execute, 4 proves, join tree, finalize) against the mock control plane, with **real proofs**: final succinct receipt VALID, encrypted input + segments at rest, heartbeat, SIGTERM exit 0 + heartbeat removed. Failure paths checked in dev mode: wrong key, missing key, unknown kind, unknown program, path escape → each reports status "error". Commit `9cb8585` |
| 4. vc-verify + programs.json | **done** | Real receipt → VALID (exit 0); one flipped byte → INVALID (exit 1); right receipt + wrong image ID → INVALID (claim digest mismatch). Decoded output of an invalid receipt is labelled "UNVERIFIED". `--json` for the bank. Decodes hash_loop and the agreed safety journal. `worker/scripts/make_programs_json.sh` writes `guests/programs.json` (both guests). Commit `8d456a0` |
| 5. fixed-point model | **done** | `guests/fixedlin`: no_std Q16.16, dot + bias + threshold, weights from input. 7 hand-computed maths tests pass; builds for the zkVM target. Commit `7d4bda5` |
| 6. DemoBank | **done** | (overnight; now 21 of 21, see section 0) 16 of 16 tests pass in `demo/.venv`, including the 2 real-receipt plumbing tests (real worker receipt + real vc-verify: valid hash-loop receipt still 403 because its journal binds no action; corrupted receipt 403). Commit `5867a9a` |
| 7. Dockerfile | written, not built | per your answer: Docker skipped tonight. Commit `fe58813` |
| Decision 4: canonical JSON | **done** | `demo/common/canonical.py` + Rust `guests/canonical` (vc-canonical). Cross test: identical bytes and sha256 on 4 tricky actions (Urdu/emoji, every escape, 64-bit edges, nesting); both reject floats. Commit `37cac47` |
| Contracts | **done** | Additions 5 to 7 appended to `docs/contracts.md` under "Additions (Day 1 night, pending Eisha's OK)"; existing text untouched (git diff: 11 lines added, 0 removed). Commit `1b15ee4` |
| A. DemoBank FastAPI | **done** | `demo/bank/app.py` (`create_app` factory), canonical.py hashing, journal = agreed 264-byte layout (now 392 bytes with policy_hash, section 0), HTTP tests via TestClient. Commit `5867a9a` |
| B. agent_safety guest | **done (dev mode)** | `guests/agent_safety`: action + policy (version, max amount, recipient allow-list, allowed types) + model bytes all from input. Passes → journal (overnight: agreed 264-byte layout; now 392 bytes with policy_hash, section 0); any failed check panics, so no receipt can exist. Classifier = marked TODO for Eisha. Overnight 11 of 11 dev-mode cases passed (now 16 of 16); action hash equals Python canonical.py. Image ID now `9343addf…` in programs.json (was `dc87f19a…`). Not proven for real overnight; **proven for real on 2026-12-09** (section 0). Commit `908a9e5` |
| C. worker/README.md | **done** (commit `9cb8585`) | run, env vars, Redis keys, blob paths and formats, encryption format, tools, tests |
| D. segment-size preview | **done** (po2 20 out of memory) | **Laptop preview, not final E5.** po2 18 and 19: 3 real runs each, medians in section 2. po2 20: first run killed for running out of memory, so the 2 remaining repeats were skipped |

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
- **For VM sizing (run closest to 8 chunks): 800 loops, 8 chunks, proof time 1018.04 s, peak RAM 4712 MB at po2 19.** At po2 20 one chunk needed more than the 7.6 GB available (killed at about 7 GB resident), so VMs proving at po2 20 need clearly more than 8 GB. (The default is now 19; section 0.)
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
throughout). The price on one machine is lift + join time: 523.70 s merged vs 463.64 s unmerged
for the same job, **about 13% more** (523.70 / 463.64 = 1.13). The extra steps are 77.4 s of lifts
+ 55.3 s of joins (the caveat below about in-process vs `r0vm` proving applies to this comparison). On the cloud, the 4 chunk proofs and lifts can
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

### Task 3: the real worker end to end (one machine, one worker, real proofs)

Same job as Task 2 (400 loops, po2 19, 4 chunks), pool `private` (input and segments AES-256-GCM
encrypted), driven through Redis with contract-format tasks. Times are the worker's own
`started_at`/`ended_at` as received by the mock control plane. Source: `bench/results/e2e_tasks.csv`
(rows with mode = real), log `bench/results/logs/e2e_real_400.log`.

| Task | Time | Output |
|---|---|---|
| execute (decrypt input, cut 4 chunks, encrypt + store) | 0.07 s | `seg/0..3.bin` |
| prove chunk 0 (decrypt + prove + lift) | 112.68 s | `rcpt/0.bin` |
| prove chunk 1 | 113.49 s | `rcpt/1.bin` |
| prove chunk 2 | 113.20 s | `rcpt/2.bin` |
| prove chunk 3 | 114.43 s | `rcpt/3.bin` |
| join 0 + 1 | 18.87 s | `rcpt/0-1.bin` |
| join 2 + 3 | 18.56 s | `rcpt/2-3.bin` |
| join 0-1 + 2-3 | 17.82 s | `rcpt/0-3.bin` |
| finalize (wrap + verify) | 0.01 s | `receipt.bin`, 223,382 B, vc-verify VALID |
| **whole job, wall time** | **512.1 s** | |

With one worker everything runs one after another, so this matches Task 2 (prove + lift about
116 s per chunk there). With 4 workers the 4 prove tasks could run at once; not measured yet.

### D. Segment-size preview: **LAPTOP PREVIEW, NOT FINAL E5**

Same job each time: hash loop, 400 loops (2,097,152 total cycles), Day 1 host (`default_prover` + `r0vm`,
composite receipt), Chrome closed, nothing else heavy running. Medians of 3 real runs.
Source: `bench/results/e5_laptop_preview.csv` (medians), `..._runs.csv` (each run), `..._status.csv`,
log `bench/results/logs/e5_laptop_preview.log`. Final E5 numbers come from the cloud machines.

| Chunk size | Chunks | Runs | Median proof time (min to max) | Median check time | Median proof size | Median peak RAM |
|---|---|---|---|---|---|---|
| po2 18 | 8 | 3 | 461.88 s (458.96 to 462.47) | 126.85 ms | 1999.5 KB | 2371 MB |
| po2 19 | 4 | 3 | 467.84 s (467.20 to 468.23) | 68.37 ms | 1047.7 KB | 4709 MB |
| po2 20 | 2 | 1 tried | **out of memory**: killed after about 80 s; r0vm had reached 7,180,872 KB (about 7.0 GB) of RAM | | | |

In plain words (laptop preview only):
- **Total proof time hardly depends on chunk size here** (about 462 s vs 468 s for the same work).
- **RAM roughly doubles each step up**: about 2.4 GB at 18, 4.7 GB at 19, more than 7.0 GB at 20 (the kill point is a lower bound, not the real peak).
- **Smaller chunks give a bigger composite proof and slower checking** (more chunk proofs). Task 2's merging removes that: the merged proof stays about 218 KB.
- For the cloud: po2 18 makes twice as many chunks to spread over workers at half the RAM per worker, which may suit small VMs. That is for the real E5 runs to show.

## 3. Blockers / failed

- **Day 1 at chunk size po2 20 does not fit in this machine's RAM.** Run 1 (200 loops, 1 chunk) was killed by the kernel out-of-memory killer after 398 s (r0vm at about 7 GB resident; WSL has 7.6 GB). All real Day 1 rows are therefore at **po2 19**. Log: `bench/results/real_run_po2_20.log`. Note: a cloud VM proving at 20 needs clearly more than 8 GB; the default is now 19 (section 0).
- Bootstrapping pip with get-pip.py was blocked by the permission system before you installed python3-pip; resolved by your install.
- My own mistakes, caught and fixed (no effect on any number above): (1) the first attempt to stop the po2-20 sweep killed its own shell, and the processes were then stopped by PID; (2) a bug in `e2e.sh` where every task would have got the same id (counter in a subshell), fixed before the first run; (3) the first try of the Task 2 baseline run never started (unquoted PATH with spaces), restarted correctly.
- Minor, not fixed: the hashloop host gives a deprecation warning for `risc0_zkvm::is_dev_mode()` (still works; left alone so the Day 1 code stays exactly as measured); a few ResourceWarnings in the bank tests (test databases not closed explicitly); the template's unused `tracing-subscriber` in agent_safety/host.

## 4. Needs your decision

- ~~Safety journal binds only `policy_version`~~: **decided and done** (section 0): journal now commits policy_hash and the bank checks it. The journal layout changed (264 → 392 bytes, contracts addition 8), so Eisha needs to OK it with the other additions.
- **The DemoBank certified model hash must stay empty until the classifier exists.** The guest's model_hash is just sha256 of the model bytes it was given; no classifier runs on them yet. The bank now fails closed while it (or the policy hash) is empty: every transfer gets 403.
- **Encryption protects segments at rest, not from the worker that proves them.** A prove task has to decrypt its segment, and a segment contains the guest's memory, which includes the secret input. So any worker given `enc_key_b64` can see the input. Proposal: high-sensitivity prove tasks only go to the private pool (the control plane's routing). Team decision.
- ~~Default po2 20 vs RAM~~: **decided and done**: default is 19 (section 0). A real prove at 20 did not fit in 7.6 GB twice; 19 peaked at about 4.7 GB, 18 at about 2.4 GB. The control plane (not Part 1) should use the same default when a job leaves `segment_po2` out.
- **Docker image (not built).** Docker Desktop is installed on Windows, but its WSL integration is off, so `docker` does not work inside this Ubuntu. Turning it on (Docker Desktop → Settings → Resources → WSL integration → Ubuntu) is your call; after that I can build `worker/Dockerfile`.
- **Lost results.** The worker retries a result report 3 times and then gives up (logged). The control plane should treat a task with no result after a timeout as failed and re-queue it. That's the control plane's side (Talha).

## 5. Check it in 2 minutes

All from `~/verifiable-cloud`, on branch `part1-overnight` (`git log --oneline` shows one commit per task).

```bash
# 1. Verify the real merged receipt from Task 2 (expect VALID, loops 400)
worker/target/release/vc-verify worker/.blobs/fixtures/hash_loop_400_real.receipt --program hash_loop

# 2. Full worker end to end in dev mode (about 2 s; expect "== E2E PASS (dev)")
SKIP_BUILD=1 worker/tests/e2e.sh dev 400 19 private

# 3. DemoBank: all 27 tests incl. the 8 real-receipt ones (expect OK)
SAFETY_RECEIPT=$PWD/worker/.blobs/fixtures/agent_safety_real_worker.receipt \
HASHLOOP_RECEIPT=$PWD/worker/.blobs/fixtures/hash_loop_400_real_worker.receipt \
VC_VERIFY=$PWD/worker/target/release/vc-verify PROGRAMS_JSON=$PWD/guests/programs.json \
  demo/.venv/bin/python -W ignore::ResourceWarning -m unittest discover -s demo/bank/tests

# 4. Canonical JSON: Python and Rust give identical bytes and hashes (expect OK)
python3 -m unittest discover -s demo/common/tests

# 5. Fixed-point maths tests (expect 7 passed)
(cd guests/fixedlin && cargo test)

# 6. Safety guest, dev mode = fake receipts, logic only (expect "16 of 16 cases passed")
(cd guests/agent_safety && RISC0_DEV_MODE=1 cargo run --release 2>&1 | grep -E "PASS|FAIL|cases passed")
```

The Task 2 real numbers come from `worker/target/release/split_prove_merge <elf> 400 19`
(about 9 minutes of real proving; don't run it alongside anything heavy).
