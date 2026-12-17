# fraud_check guest

RISC Zero 3.1.0 guest that runs Eisha's fraud model (`weights.json`, see `docs/models.md`) on a
**batch of transactions** and commits only the model hash, the batch size and **how many were
flagged** (docs/contracts.md addition 11). The transactions themselves stay private.

## Inputs (`env::read`, risc0 serde words, in this order)

1. `weights: Vec<i32>`: the 29 weights of `weights.json` (Q16.16; features V1..V28, Amount).
2. `bias_s2: i64`: `bias_s2` of `weights.json` (scale 2^32).
3. `transactions: Vec<i32>`: the batch flattened, n x 29 values, each `round(x * 2^16)` (the `x` rows
   of `test_transactions.json`). Must be a non-empty multiple of 29.

Rule, exact integer arithmetic (`guests/fixedlin` `WideLinearModel`): **fraud ⇔ dot(weights, x) +
bias_s2 >= 0**, with the dot product kept at scale 2^32 (no rounding, no saturation).

## Journal (136 bytes)

| Field | Type | Value |
|---|---|---|
| `model_hash` | `[u8; 32]` | sha256(u32_le(29) ‖ i32_le(w[0..29]) ‖ i64_le(bias_s2)) |
| `n_transactions` | `u32` | batch size |
| `flagged` | `u32` | how many the model flags as fraud |

## Tests and input files

```bash
RISC0_DEV_MODE=1 cargo run --release     # DEV MODE (fake receipts): each of the 498 rows alone + whole file + bad inputs
target/release/host write-input weights.json test_transactions.json in.dat [count]   # worker input
```

**Checked:** DEV MODE (fake receipts, logic only), 5 of 5 checks: each of the 498 rows of
`test_transactions.json` run alone gives its expected `fixed` verdict; the whole file as one batch
gives n 498, flagged 101 (= the number of `fixed == 1`); 28 weights, an empty batch and a batch that
is not a multiple of 29 are rejected. Log: `worker/results/dev/logs/fraud_dev.log` (the host writes it itself: dev-mode logs go to
`worker/results/dev/logs/`, a real run's to `bench/results/logs/fraud_real.log`).

**Real proof through the worker** (2026-12-13, laptop, one worker, pool private, po2 default 19): all
498 rows as one batch (`bench/inputs/fraud_check.bin`) = **1 segment**, 524,288 cycles (380,140 user).
Prove + lift **112.31 s**, job wall time **115.1 s**, succinct receipt 223,386 B, peak RSS 4,821,556 KB.
vc-verify **VALID**: `{"flagged":101,"model_hash":"ad3323f1…","transactions":498}`.
Log: `bench/results/logs/e2e_real_fraud_check.log`.
