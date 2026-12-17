//! fraud_check guest: runs Eisha's fraud model (guests/fraud/weights.json, docs/models.md) on a
//! batch of transactions and commits how many were flagged. Contracts addition 11.
//!
//! Inputs (env::read, risc0 serde words, in this order; nothing is hard-coded):
//!   1. weights: Vec<i32>          29 weights, Q16.16 (features V1..V28, Amount)
//!   2. bias_s2: i64               bias at scale 2^32
//!   3. transactions: Vec<i32>     the batch, flattened: n x 29 features, each round(x * 2^16)
//!
//! Rule (exact integer arithmetic, guests/fixedlin WideLinearModel):
//!   fraud  <=>  dot(weights, x) + bias_s2 >= 0          (dot at scale 2^32, no rounding)
//!
//! Journal (risc0 serde, 34 words = 136 bytes):
//!   model_hash: [u8; 32]   sha256(u32_le(29) || i32_le(w[0..29]) || i64_le(bias_s2))
//!   n_transactions: u32
//!   flagged: u32           how many transactions the model flags as fraud
//! The transactions themselves never leave the guest.

use fixedlin::{Fx, WideLinearModel};
use risc0_zkvm::guest::env;
use risc0_zkvm::sha::{Impl, Sha256};
use serde::Serialize;

const N_FEATURES: usize = 29;

/// Field order is the journal layout (docs/contracts.md, addition 11); do not reorder.
#[derive(Serialize)]
struct FraudJournal {
    model_hash: [u8; 32],
    n_transactions: u32,
    flagged: u32,
}

fn main() {
    // weights: Vec<i32> read straight into the model_hash preimage [u32 len, i32 w[29], i64 bias]
    // (little-endian words; risc0 serde sends an i64 as two words, low word first).
    let len: u32 = env::read();
    assert!(len as usize == N_FEATURES, "REJECT: model must have exactly 29 weights");
    let mut pre = vec![0u32; 1 + N_FEATURES + 2];
    pre[0] = len;
    env::read_slice(&mut pre[1..=N_FEATURES]);
    let bias_s2: i64 = env::read();
    pre[N_FEATURES + 1] = bias_s2 as u64 as u32;
    pre[N_FEATURES + 2] = ((bias_s2 as u64) >> 32) as u32;
    // SAFETY: i32 and u32 have the same size and alignment; any bit pattern is valid for both.
    let weights: &[i32] = unsafe { core::slice::from_raw_parts(pre[1..=N_FEATURES].as_ptr() as *const i32, N_FEATURES) };

    let n_values: u32 = env::read();
    let n_values = n_values as usize;
    assert!(n_values > 0 && n_values % N_FEATURES == 0, "REJECT: transactions must be a non-empty multiple of 29 values");
    let mut txs = vec![0i32; n_values];
    env::read_slice(&mut txs);

    let model = WideLinearModel::new(Fx::slice_from_raw(weights), bias_s2);
    let mut flagged: u32 = 0;
    for tx in txs.chunks_exact(N_FEATURES) {
        if model.is_positive(Fx::slice_from_raw(tx)).expect("29 features") {
            flagged += 1;
        }
    }

    // SAFETY: viewing initialized u32s as bytes (riscv32 is little-endian).
    let pre_bytes: &[u8] = unsafe { core::slice::from_raw_parts(pre.as_ptr() as *const u8, pre.len() * 4) };
    let model_hash: [u8; 32] = Impl::hash_bytes(pre_bytes).as_bytes().try_into().unwrap();
    env::commit(&FraudJournal { model_hash, n_transactions: (n_values / N_FEATURES) as u32, flagged });
}
