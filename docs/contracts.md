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
The execute task message carries an optional "segment_po2" field (copied from the job submit; default 20 if missing).

### 7. Input blobs
For high/medium jobs the input is encrypted with the same per-job key and format as segments: 12-byte random nonce followed by AES-256-GCM ciphertext+tag. That exact format is used everywhere.
