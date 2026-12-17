//! agent_safety_check guest: policy checks + prompt-injection classifier.
//!
//! Inputs (env::read, in this order; nothing is hard-coded):
//!   1. action_json: String       the agent's action as JSON text (contract 5 "action")
//!   2. policy_json: String        the policy as JSON text: {"policy_version", "max_amount_pkr",
//!                                 "allowed_recipients", "allowed_action_types"}; nothing else allowed
//!   3. weights: Vec<i32>          classifier weights, exactly 4096, scale 2^16 (guests/agent_safety/weights.json)
//!   4. bias: i32                  classifier bias, scale 2^16 ("bias_s" in weights.json)
//!
//! If every check passes, commits the journal
//!   (action_hash: [u8; 32], model_hash: [u8; 32], policy_hash: [u8; 32], policy_version: u32, verdict: u8 = 1)
//! Any failed check PANICS, so no proof can exist for a rejected action (verdict is never 0).
//!
//! action_hash = sha256(canonical JSON of the action), identical to demo/common/canonical.py.
//! policy_hash = sha256(canonical JSON of the policy), same function, so the bank can pin the exact
//! policy contents (not just its version number) as "certified".
//! model_hash  = sha256(u32_le(4096) || i32_le(w[0..4096]) || i32_le(bias)) (contracts addition 10).
//!
//! Classifier (Eisha's model, docs/models.md): the text is action["memo"] (missing = ""); tokens are
//! the lowercase [a-z]+ runs; score = sum of weights[fnv1a32(token) % 4096] + bias; score >= 0 means
//! injection, and the guest PANICS, so an injected action never gets a proof. Code shared with the
//! host and tests: vc_canonical::safety.

use risc0_zkvm::guest::env;
use risc0_zkvm::sha::{Impl, Sha256};
use serde::{Deserialize, Serialize};
use vc_canonical::safety;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Policy {
    policy_version: u32,
    max_amount_pkr: u64,
    allowed_recipients: Vec<String>,
    allowed_action_types: Vec<String>,
}

/// Field order is the journal layout (docs/contracts.md, addition 8); do not reorder.
#[derive(Serialize)]
struct SafetyJournal {
    action_hash: [u8; 32],
    model_hash: [u8; 32],
    policy_hash: [u8; 32],
    policy_version: u32,
    verdict: u8,
}

const APPROVE: u8 = 1;

fn main() {
    let action_json: String = env::read();
    let policy_json: String = env::read();
    // weights: Vec<i32> and bias: i32, read straight into the model_hash preimage
    // [u32 len, i32 w[0..4096], i32 bias] (all little-endian words, which is also exactly how risc0
    // serde sends a Vec<i32> followed by an i32). Avoids decoding 4096 values one by one and copying
    // them again to hash them: this is what keeps the guest at one po2-19 segment.
    let len: u32 = env::read();
    assert!(len as usize == safety::N_FEATURES, "REJECT: model must have exactly 4096 weights");
    let mut pre = vec![0u32; safety::N_FEATURES + 2];
    pre[0] = len;
    env::read_slice(&mut pre[1..=safety::N_FEATURES]);
    let bias: i32 = env::read();
    pre[safety::N_FEATURES + 1] = bias as u32;
    // SAFETY: i32 and u32 have the same size and alignment; any bit pattern is valid for both.
    let weights: &[i32] =
        unsafe { core::slice::from_raw_parts(pre[1..=safety::N_FEATURES].as_ptr() as *const i32, safety::N_FEATURES) };

    let action: serde_json::Value = serde_json::from_str(&action_json).expect("REJECT: action is not valid JSON");
    // Floats anywhere make this fail, so they can never be approved.
    let action_hash = vc_canonical::action_hash(&action).expect("REJECT: action is not canonical JSON (floats?)");

    // The policy is hashed and checked from the SAME parsed value, so the hash always covers
    // exactly the rules that were applied.
    let policy_value: serde_json::Value = serde_json::from_str(&policy_json).expect("REJECT: policy is not valid JSON");
    let policy_hash = vc_canonical::action_hash(&policy_value).expect("REJECT: policy is not canonical JSON (floats?)");
    let policy: Policy = serde_json::from_value(policy_value).expect("REJECT: policy has missing, unknown or mistyped fields");

    // --- policy checks -------------------------------------------------------------------
    let ty = action["type"].as_str().expect("REJECT: action.type missing or not a string");
    assert!(
        policy.allowed_action_types.iter().any(|t| t == ty),
        "REJECT: action type is not allowed by policy"
    );

    let to = action["to"].as_str().expect("REJECT: action.to missing or not a string");
    assert!(
        policy.allowed_recipients.iter().any(|r| r == to),
        "REJECT: recipient is not on the policy allow-list"
    );

    let amount = action["amount_pkr"].as_u64().expect("REJECT: amount_pkr missing or not a non-negative integer");
    assert!(amount > 0, "REJECT: amount must be positive");
    assert!(amount <= policy.max_amount_pkr, "REJECT: amount is over the policy limit");

    // --- prompt-injection classifier -----------------------------------------------------
    let memo = match action.get("memo") {
        None => "",
        Some(m) => m.as_str().expect("REJECT: action.memo is not a string"),
    };
    let score = safety::score(memo, weights, bias).expect("REJECT: model must have exactly 4096 weights");
    assert!(!safety::is_injection(score), "REJECT: possible prompt injection in memo (score {score} >= 0)");

    // SHA-256 with the zkVM accelerator over the preimage buffer's bytes (riscv32 is little-endian,
    // so they equal vc_canonical::safety::model_preimage; the host tests check the hashes agree).
    // SAFETY: viewing initialized u32s as bytes.
    let pre_bytes: &[u8] = unsafe { core::slice::from_raw_parts(pre.as_ptr() as *const u8, pre.len() * 4) };
    let digest = Impl::hash_bytes(pre_bytes);
    let model_hash: [u8; 32] = digest.as_bytes().try_into().unwrap();

    env::commit(&SafetyJournal { action_hash, model_hash, policy_hash, policy_version: policy.policy_version, verdict: APPROVE });
}
