//! agent_safety_check guest: POLICY PART ONLY.
//!
//! Inputs (env::read, in this order; nothing is hard-coded):
//!   1. action_json: String       the agent's action as JSON text (contract 5 "action")
//!   2. policy_json: String        the policy as JSON text: {"policy_version", "max_amount_pkr",
//!                                 "allowed_recipients", "allowed_action_types"}; nothing else allowed
//!   3. model_bytes: Vec<u8>       classifier parameters (TODO slot below; hashed into model_hash)
//!
//! If every check passes, commits the journal
//!   (action_hash: [u8; 32], model_hash: [u8; 32], policy_hash: [u8; 32], policy_version: u32, verdict: u8 = 1)
//! Any failed check PANICS, so no proof can exist for a rejected action (verdict is never 0).
//!
//! action_hash = sha256(canonical JSON of the action), identical to demo/common/canonical.py.
//! policy_hash = sha256(canonical JSON of the policy), same function, so the bank can pin the exact
//! policy contents (not just its version number) as "certified".

use risc0_zkvm::guest::env;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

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
    let model_bytes: Vec<u8> = env::read();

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

    // --- TODO(injection classifier, owner: Eisha) ----------------------------------------
    // Not built on purpose: the word-hashing / feature step depends on Eisha's choices.
    // Plan: features = hash_words(action["memo"]) (Eisha's scheme); weights, bias and threshold
    // decoded from `model_bytes`; then guests/fixedlin LinearModel::exceeds_threshold(features)
    // and PANIC ("REJECT: possible prompt injection") if it exceeds the threshold.
    // Until then NO classifier runs: model_hash below only commits to the bytes given.
    // The DemoBank's certified model hash must stay EMPTY until this is implemented.
    // --------------------------------------------------------------------------------------
    let model_hash: [u8; 32] = Sha256::digest(&model_bytes).into();

    env::commit(&SafetyJournal { action_hash, model_hash, policy_hash, policy_version: policy.policy_version, verdict: APPROVE });
}
