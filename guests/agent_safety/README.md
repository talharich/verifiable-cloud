# agent_safety_check guest (policy checks + prompt-injection classifier)

RISC Zero 3.1.0 guest that checks an AI agent's bank action against a policy and a prompt-injection
classifier and, only if every check passes, commits a journal that DemoBank verifies
(docs/contracts.md, contract 5 and additions 8 and 10). A failed check **panics**, so a rejected
action can never get a receipt.

Status (2026-12-13): policy checks and Eisha's classifier (`weights.json`, `docs/models.md`) are both
in. DemoBank's shipped config certifies this classifier and `policy.json`.

## Inputs (`env::read`, in this order)

1. `action_json: String`: the action as JSON text (contract 5 `action`).
2. `policy_json: String`: the policy as JSON text, with exactly these fields (anything else is rejected):
   ```json
   {"policy_version": 3, "max_amount_pkr": 50000,
    "allowed_recipients": ["ACC-2042"], "allowed_action_types": ["transfer"]}
   ```
3. `weights: Vec<i32>`: exactly 4096 classifier weights, scale 2^16 (`weights` in `weights.json`).
4. `bias: i32`: classifier bias, scale 2^16 (`bias_s` in `weights.json`).

Checks: action is canonical JSON (no floats), `type` is allowed, `to` is on the allow-list,
`0 < amount_pkr <= max_amount_pkr`, and the memo is not a prompt injection.

Classifier, exactly as `weights.json` / `docs/models.md`: the text is `action.memo` (missing = `""`,
not a string = rejected); tokens = runs of `a`-`z` after lowercasing; bucket = FNV-1a 32 of the token
% 4096; score = sum of `weights[bucket]` over the tokens + bias (exact integer). **score >= 0 =
injection = panic.** The code is `vc_canonical::safety` (guests/canonical), shared with the host
tests; Python twin in `demo/common/canonical.py`.

The guest reads the weights straight into the model_hash preimage and hashes it with the zkVM's
SHA-256 accelerator: the honest demo action takes 103,017 user cycles, i.e. **1 segment** at po2 19.
(Decoding a serde `Vec<i32>` and copying it to hash took 785,526 cycles = 2 segments; the old
18 KB `Vec<u8>` model took 9.)

## Journal (392 bytes, risc0 serde; each `u8` takes a 4-byte word)

| Field | Type | Value |
|---|---|---|
| `action_hash` | `[u8; 32]` | sha256(canonical JSON of the action) |
| `model_hash` | `[u8; 32]` | sha256(u32_le(4096) ‖ i32_le(w[0..4096]) ‖ i32_le(bias)), contracts addition 10 |
| `policy_hash` | `[u8; 32]` | sha256(canonical JSON of the policy) |
| `policy_version` | `u32` | from the policy |
| `verdict` | `u8` | always 1 (approve) |

Canonical JSON = keys sorted, no whitespace, UTF-8, integers only: `demo/common/canonical.py` and
its Rust twin `guests/canonical` (vc-canonical). The guest hashes and applies the policy from the
same parsed value, so `policy_hash` covers exactly the rules that were checked. Key order and
spacing in the policy JSON do not change the hash; any change to a limit or list does, even when
`policy_version` stays the same.

## Certifying a policy and a model for DemoBank

```bash
python3 demo/bank/bank_core.py policy-hash guests/agent_safety/policy.json   # 29ec5fd1...
python3 demo/bank/bank_core.py model-hash guests/agent_safety/weights.json   # ee84bc13...
```

Put the results in `demo/bank/config.json` as `certified_policy_hash` / `certified_model_hash`
(done for these two files). The bank refuses (403) any
journal whose `policy_hash` differs, and refuses **everything** while `certified_policy_hash` or
`certified_model_hash` is empty.

## Tests

```bash
RISC0_DEV_MODE=1 cargo run --release     # 28 cases: approvals check the full journal, rejections must panic
```

The 28 cases: the 16 policy cases, 3 memo edge cases, every string of `test_strings.json` as the
memo of an allowed action (injections must be rejected by the classifier with exactly the expected
score in the panic message), the 4 expected scores from the shared classifier code, and a model with
4095 weights.

Dev mode runs the guest code for real but makes **fake** receipts, so it tests the logic only.
Log of the last run: `worker/results/dev/logs/agent_safety_dev.log` (the host writes it itself; a real run
writes `bench/results/logs/agent_safety_real.log`: `bench/results/` is for real proofs only). After changing the guest, rerun
`worker/scripts/make_programs_json.sh` so `guests/programs.json` has the new image ID.

**Real proof through the worker, with the classifier** (2026-12-13, laptop, one worker, pool
private, po2 default 19): the honest demo action (`bench/inputs/safety_action.json`, rent 5,000 PKR
to ACC-2042), `policy.json` and `weights.json` ran as **1 segment**, 262,144 cycles (103,017 user).
Prove + lift took **64.33 s**, the job's wall time was **67.2 s**, the final succinct receipt is 223,642 B,
peak RSS 2,412,016 KB. vc-verify says **VALID** and decodes model_hash `ee84bc13…`, policy_hash
`29ec5fd1…`. DemoBank accepts it once and refuses it in every other case (`RealSafetyReceiptTests`).
Log: `bench/results/logs/e2e_real_agent_safety_classifier.log`.
(The 2026-12-09 real proof of the policy-only guest is in `e2e_real_agent_safety.log`.)

To make the guest's input file for the worker (or run `bench/make_inputs.py`, byte-identical):

```bash
target/release/host write-input action.json policy.json weights.json input.dat   # risc0 serde words, as env::write sends them
```
