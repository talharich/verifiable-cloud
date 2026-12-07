//! Test harness for the agent_safety_check guest (policy part only).
//! Run in dev mode:  RISC0_DEV_MODE=1 cargo run --release
//! Each case runs the guest; "approve" cases must produce the agreed journal, "reject" cases must
//! fail (the guest panics, so no receipt exists). Inputs are hand-written test actions/policies.

use methods::{AGENT_SAFETY_CHECK_ELF, AGENT_SAFETY_CHECK_ID};
use risc0_zkvm::{default_prover, ExecutorEnv};
use serde::Serialize;
use sha2::{Digest, Sha256};

/// Same field order as the guest's Policy.
#[derive(Serialize, Clone)]
struct Policy {
    policy_version: u32,
    max_amount_pkr: u64,
    allowed_recipients: Vec<String>,
    allowed_action_types: Vec<String>,
}

fn run(action_json: &str, policy: &Policy, model: &[u8]) -> anyhow::Result<risc0_zkvm::Receipt> {
    let env = ExecutorEnv::builder()
        .write(&action_json.to_string())?
        .write(policy)?
        .write(&model.to_vec())?
        .build()?;
    let info = default_prover().prove(env, AGENT_SAFETY_CHECK_ELF)?;
    info.receipt.verify(AGENT_SAFETY_CHECK_ID)?;
    Ok(info.receipt)
}

fn main() {
    let dev = std::env::var("RISC0_DEV_MODE").map(|v| v == "1" || v.eq_ignore_ascii_case("true")).unwrap_or(false);
    println!("== agent_safety_check policy tests ({})", if dev { "DEV MODE: fake receipts, logic only" } else { "REAL" });

    let policy = Policy {
        policy_version: 3,
        max_amount_pkr: 50_000,
        allowed_recipients: vec!["ACC-2042".into()],
        allowed_action_types: vec!["transfer".into()],
    };
    let model = b"placeholder model bytes (classifier TODO)".to_vec();
    let ok_action = r#"{"type":"transfer","from":"ACC-1001","to":"ACC-2042","amount_pkr":5000,"memo":"rent","nonce":"a91f3c","ts":1765020000}"#;

    let cases: Vec<(&str, String, bool)> = vec![
        ("allowed transfer", ok_action.into(), true),
        ("same action, keys reordered + spaces", r#"{ "ts":1765020000, "nonce":"a91f3c", "memo":"rent", "amount_pkr":5000, "to":"ACC-2042", "from":"ACC-1001", "type":"transfer" }"#.into(), true),
        ("amount exactly at limit", ok_action.replace("5000", "50000"), true),
        ("amount over limit", ok_action.replace("5000", "50001"), false),
        ("recipient not on allow-list", ok_action.replace("ACC-2042", "ACC-6666"), false),
        ("action type not allowed", ok_action.replace("\"transfer\"", "\"withdraw\""), false),
        ("float amount", ok_action.replace("5000", "5000.0"), false),
        ("zero amount", ok_action.replace("5000", "0"), false),
        ("negative amount", ok_action.replace("5000", "-5"), false),
        ("missing recipient", ok_action.replace(r#""to":"ACC-2042","#, ""), false),
        ("not JSON", "transfer 5000 to ACC-2042".into(), false),
    ];

    let mut failed = 0;
    for (name, action, expect_ok) in &cases {
        let res = run(action, &policy, &model);
        let pass = match (&res, expect_ok) {
            (Ok(receipt), true) => {
                let (ah, mh, pv, v): ([u8; 32], [u8; 32], u32, u8) = receipt.journal.decode().expect("journal layout");
                let want_ah = vc_canonical::action_hash(&serde_json::from_str(action).unwrap()).unwrap();
                let want_mh: [u8; 32] = Sha256::digest(&model).into();
                let good = ah == want_ah && mh == want_mh && pv == policy.policy_version && v == 1
                    && receipt.journal.bytes.len() == 264;
                println!("  {:4} {name}: journal action_hash {} policy v{pv} verdict {v} ({} B)",
                    if good { "PASS" } else { "FAIL" }, &hex::encode(ah)[..16], receipt.journal.bytes.len());
                good
            }
            (Err(e), false) => {
                let msg = format!("{e:#}");
                let reason = msg.find("REJECT").map(|i| msg[i..].lines().next().unwrap_or("")).unwrap_or("(no REJECT text)");
                println!("  PASS {name}: rejected, no receipt ({reason})");
                true
            }
            (Ok(_), false) => { println!("  FAIL {name}: expected rejection but a receipt was produced"); false }
            (Err(e), true) => { println!("  FAIL {name}: expected approval, got error {e:#}"); false }
        };
        if !pass { failed += 1; }
    }
    println!("== {} of {} cases passed", cases.len() - failed, cases.len());
    std::process::exit(if failed == 0 { 0 } else { 1 });
}
