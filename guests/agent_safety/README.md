# agent_safety_check guest (policy part)

RISC Zero 3.1.0 guest that checks an AI agent's bank action against a policy and, only if every
check passes, commits a journal that DemoBank verifies (docs/contracts.md, contract 5 and
addition 8). A failed check **panics**, so a rejected action can never get a receipt.

Status: the **policy checks are done**; the prompt-injection classifier is a marked TODO waiting on
Eisha's model weights. Until it exists the guest only hashes the model bytes it is given, and
DemoBank's certified model hash stays empty, so the bank refuses every transfer (fail closed).

## Inputs (`env::read`, in this order)

1. `action_json: String`: the action as JSON text (contract 5 `action`).
2. `policy_json: String`: the policy as JSON text, with exactly these fields (anything else is rejected):
   ```json
   {"policy_version": 3, "max_amount_pkr": 50000,
    "allowed_recipients": ["ACC-2042"], "allowed_action_types": ["transfer"]}
   ```
3. `model_bytes: Vec<u8>`: classifier parameters (hashed into `model_hash`).

Checks: action is canonical JSON (no floats), `type` is allowed, `to` is on the allow-list,
`0 < amount_pkr <= max_amount_pkr`.

## Journal (392 bytes, risc0 serde; each `u8` takes a 4-byte word)

| Field | Type | Value |
|---|---|---|
| `action_hash` | `[u8; 32]` | sha256(canonical JSON of the action) |
| `model_hash` | `[u8; 32]` | sha256(model bytes) |
| `policy_hash` | `[u8; 32]` | sha256(canonical JSON of the policy) |
| `policy_version` | `u32` | from the policy |
| `verdict` | `u8` | always 1 (approve) |

Canonical JSON = keys sorted, no whitespace, UTF-8, integers only: `demo/common/canonical.py` and
its Rust twin `guests/canonical` (vc-canonical). The guest hashes and applies the policy from the
same parsed value, so `policy_hash` covers exactly the rules that were checked. Key order and
spacing in the policy JSON do not change the hash; any change to a limit or list does, even when
`policy_version` stays the same.

## Certifying a policy for DemoBank

```bash
python3 demo/bank/bank_core.py policy-hash my_policy.json   # prints the hex hash
```

Put the result in `demo/bank/config.json` as `certified_policy_hash`. The bank refuses (403) any
journal whose `policy_hash` differs, and refuses **everything** while `certified_policy_hash` or
`certified_model_hash` is empty.

## Tests

```bash
RISC0_DEV_MODE=1 cargo run --release     # 16 cases: approvals check the full journal, rejections must panic
```

Dev mode runs the guest code for real but makes **fake** receipts, so it tests the logic only.
Log of the last run: `bench/results/logs/agent_safety_dev.log`. After changing the guest, rerun
`worker/scripts/make_programs_json.sh` so `guests/programs.json` has the new image ID.
