# Shared contracts (frozen Day 1)

## 1. Job submit (POST /jobs, client to control plane)
{
  "program": "agent_safety_check",
  "input_b64": "<secret input, base64>",
  "sensitivity": "high",
  "segment_po2": 19
}
sensitivity is high | medium | low. program maps to a guest ELF and image ID listed in programs.json (produced by Part 1).

## 2. Task message (control plane pushes to q:<pool> in Redis)
{
  "task_id": "t_81",
  "job_id": "j_12",
  "kind": "execute | prove | join | finalize",
  "pool": "private",
  "program": "agent_safety_check",
  "input_key": "jobs/j_12/input.bin",
  "segment_key": "jobs/j_12/seg/3.bin",
  "left_key": "jobs/j_12/rcpt/0-1.bin",
  "right_key": "jobs/j_12/rcpt/2-3.bin",
  "output_key": "jobs/j_12/rcpt/0-3.bin",
  "enc_key_b64": "<per-job AES-256 key, only for high/medium>"
}
Fields not used by a task kind are left out.

## 3. Task result (worker calls POST /tasks/{task_id}/done)
{
  "task_id": "t_81",
  "status": "ok",
  "worker_id": "pub-vm-2",
  "pool": "public",
  "started_at": 1764060000.12,
  "ended_at": 1764060041.80,
  "output_key": "jobs/j_12/rcpt/3.bin",
  "segments": 16,
  "cycles": 8388608,
  "error": null
}
segments and cycles are only filled by execute tasks.

## 4. Worker heartbeat (worker sets worker:<id> in Redis every 5 s with a 15 s expiry)
{ "worker_id": "pub-vm-2", "pool": "public", "state": "busy", "task_id": "t_81" }

## 5. Agent action to DemoBank (POST /transfer, agent to bank)
{
  "action": {
    "type": "transfer",
    "from": "ACC-1001",
    "to": "ACC-2042",
    "amount_pkr": 5000,
    "memo": "rent",
    "nonce": "a91f3c",
    "ts": 1765020000
  },
  "receipt_b64": "<final receipt from the engine>"
}
The bank accepts only if the receipt verifies, the journal's action hash equals sha256(action) of what it received, the journal's model hash is the one registered as certified, and the verdict is approve. The nonce stops one proof being reused for a second transfer.

## Additions (Day 1 night, pending Eisha's OK)

### 5. Finalize input
The finalize task uses input_key = the root (fully joined) receipt. The journal is always stored by the execute step at jobs/<job_id>/journal.bin, and finalize reads it from there.

### 6. Segment po2
The execute task message carries an optional "segment_po2" field (copied from the job submit; default 19 if missing). 19 rather than 20 because a real prove at 20 did not fit in 7.6 GB of RAM, while 19 peaked at about 4.7 GB.

### 7. Input blobs
For high/medium jobs the input is encrypted with the same per-job key and format as segments: 12-byte random nonce followed by AES-256-GCM ciphertext+tag. That exact format is used everywhere.

### 8. Safety journal and DemoBank checks
The agent_safety_check guest reads, in order: the action as JSON text, the policy as JSON text, and the model (since addition 10: weights and bias, not bytes). The policy JSON has exactly the fields policy_version, max_amount_pkr, allowed_recipients and allowed_action_types; anything else is rejected.
If every check passes it commits, in this order (risc0 serde, each u8 takes a 4-byte word, 392 bytes in total):
  action_hash: [u8; 32]   = sha256(canonical JSON of the action)
  model_hash: [u8; 32]    = sha256 of the model (definition in addition 10)
  policy_hash: [u8; 32]   = sha256(canonical JSON of the policy)
  policy_version: u32
  verdict: u8             = 1 (approve; a rejected action panics, so it never gets a receipt)
Canonical JSON is the same for action and policy: keys sorted, no whitespace, UTF-8, integers only (demo/common/canonical.py, Rust twin vc-canonical).
On top of contract 5, DemoBank also requires the journal's policy hash to equal its configured "certified policy hash". It fails closed: while the certified model hash or the certified policy hash is empty, every transfer is refused with 403.

### 9. dev_mode in the task result (proposed by Part 2, Dec 13, pending Part 1)
The task result (contract 3) may carry an optional "dev_mode": true|false. vc-worker sets it on every
result from risc0's dev-mode check (true = RISC0_DEV_MODE=1, the receipt is FAKE). The control plane
stores it as task.dev_mode, and job.dev_mode = true if any task of the job reported true. A worker that
leaves it out is still accepted: the job then shows dev_mode null (unknown), never "real".
(infra/INTEGRATION_ISSUES.md #4.) The control plane side is done; vc-worker still has to send it.
Part 1 (Dec 13): vc-worker on branch part1-integration-fixes always sends it (ok, error and bad-message results).

### 10. Safety classifier input and model_hash (integration issue 9; replaces "model bytes" in 8)
The agent_safety_check guest reads, in order (risc0 serde words): action_json: String, policy_json: String,
weights: Vec<i32> (exactly 4096 values, scale 2^16), bias: i32 (scale 2^16). These are "weights" and "bias_s" of
guests/agent_safety/weights.json. Any other number of weights is rejected.
Classifier (Eisha's model, docs/models.md): the text is action.memo (a missing memo counts as ""; a memo that is not
a string is rejected). Tokens = the runs of a-z after lowercasing (Unicode lowercase, like Python str.lower());
bucket = FNV-1a 32 of the token % 4096; score = sum of weights[bucket] over all tokens + bias, exact integer.
score >= 0 means injection: the guest panics, so no receipt exists.
model_hash = sha256( u32_le(4096) || i32_le(weights[0]) || ... || i32_le(weights[4095]) || i32_le(bias) ), 16,392 bytes.
Python: demo/common/canonical.py safety_model_hash; Rust: vc_canonical::safety::model_hash. The journal layout of
addition 8 is unchanged (392 bytes).


### 11. fraud_check guest (integration issue 9)
Program name fraud_check (guests/fraud). Input, in order (risc0 serde words): weights: Vec<i32> (exactly 29, Q16.16,
features V1..V28 and Amount), bias_s2: i64 (scale 2^32; two words, low first), transactions: Vec<i32> (the batch
flattened, n x 29 values, each round(x * 2^16); n >= 1). These are "weights", "bias_s2" and the "x" rows of
guests/fraud/weights.json and test_transactions.json; bench/make_inputs.py writes bench/inputs/fraud_check.bin.
Rule, exact integers: fraud <=> dot(weights, x) + bias_s2 >= 0, the dot product kept at scale 2^32 (no rounding).
Journal (risc0 serde, 136 bytes): model_hash: [u8; 32] = sha256(u32_le(29) || i32_le(w[0..29]) || i64_le(bias_s2)),
n_transactions: u32, flagged: u32. The transactions themselves are not in the journal.

### 12. Storage keys start with the pool (integration issue 16; replaces the key examples of contract 2 and the path in addition 5)
Every blob key is <pool>/jobs/<job_id>/..., where <pool> is the job's pool (private | confidential | public), the same
value as the task message's "pool" field. A job's tasks all run in job.pool, so one prefix per job. Example task:
  "input_key": "public/jobs/j_12/input.bin", "segment_key": "public/jobs/j_12/seg/3.bin",
  "left_key": "public/jobs/j_12/rcpt/0-1.bin", "right_key": "public/jobs/j_12/rcpt/2-3.bin",
  "output_key": "public/jobs/j_12/rcpt/0-3.bin"
Contract 2's example keys (jobs/j_12/...) are only text and are replaced by this layout; so is addition 5's
jobs/<job_id>/journal.bin, which becomes <pool>/jobs/<job_id>/journal.bin.
- Keys the worker builds itself use the task's "pool": the segments <pool>/jobs/<job_id>/seg/<i>.bin and the journal
  <pool>/jobs/<job_id>/journal.bin (written by execute, read by the last prove and by finalize). Every other key comes
  from the task message and is used exactly as given (the control plane builds it with the same prefix).
- The worker refuses (status "error", nothing read or written) a task whose pool or job_id is not a plain name
  (a-z, A-Z, 0-9, _ or -), so neither can change the prefix.
- Deleting a job's blobs: delete the prefix <pool>/jobs/<job_id>/.
- Why: a storage user can then be limited to one pool's prefix (e.g. s3:GetObject/PutObject/DeleteObject on
  arn:aws:s3:::vc-blobs/public/*), so a public VM holds no credentials for private or confidential blobs.
