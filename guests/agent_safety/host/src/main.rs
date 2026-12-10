//! Test harness for the agent_safety_check guest (policy part only).
//! Run in dev mode:  RISC0_DEV_MODE=1 cargo run --release
//! Each case runs the guest; "approve" cases must produce the agreed journal, "reject" cases must
//! fail (the guest panics, so no receipt exists). Inputs are hand-written test actions/policies.

use methods::{AGENT_SAFETY_CHECK_ELF, AGENT_SAFETY_CHECK_ID};
use risc0_zkvm::{default_prover, ExecutorEnv};
use serde::Serialize;
use sha2::{Digest, Sha256};

/// Same fields as the guest's Policy. Sent to the guest as JSON text (field order does not
/// matter: the guest hashes the canonical form).
#[derive(Serialize, Clone)]
struct Policy {
    policy_version: u32,
    max_amount_pkr: u64,
    allowed_recipients: Vec<String>,
    allowed_action_types: Vec<String>,
}

fn run(action_json: &str, policy_json: &str, model: &[u8]) -> anyhow::Result<risc0_zkvm::Receipt> {
    let env = ExecutorEnv::builder()
        .write(&action_json.to_string())?
        .write(&policy_json.to_string())?
        .write(&model.to_vec())?
        .build()?;
    let info = default_prover().prove(env, AGENT_SAFETY_CHECK_ELF)?;
    info.receipt.verify(AGENT_SAFETY_CHECK_ID)?;
    Ok(info.receipt)
}

/// `host write-input <action.json> <policy.json> <model file> <out>`: writes the guest input exactly
/// as ExecutorEnvBuilder::write would send it (risc0 serde words, little-endian), so the worker can
/// run this guest from an input blob (it passes input blobs with write_slice).
fn write_input(args: &[String]) -> anyhow::Result<()> {
    let [action, policy, model, out] = args else { anyhow::bail!("usage: host write-input <action.json> <policy.json> <model file> <out>") };
    let mut words = risc0_zkvm::serde::to_vec(&std::fs::read_to_string(action)?)?;
    words.extend(risc0_zkvm::serde::to_vec(&std::fs::read_to_string(policy)?)?);
    words.extend(risc0_zkvm::serde::to_vec(&std::fs::read(model)?)?);
    let bytes: Vec<u8> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
    std::fs::write(out, &bytes)?;
    println!("wrote {} bytes of guest input to {out}", bytes.len());
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("write-input") {
        if let Err(e) = write_input(&args[1..]) { eprintln!("{e:#}"); std::process::exit(2); }
        return;
    }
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

    let policy_json = serde_json::to_string(&policy).unwrap();
    // Same policy, keys in another order and with spaces: must give the same policy_hash.
    let policy_json_reordered = r#"{ "allowed_action_types":["transfer"], "allowed_recipients":["ACC-2042"], "max_amount_pkr":50000, "policy_version":3 }"#.to_string();
    // Looser policy with the SAME version number: must give a different policy_hash.
    let looser = Policy { max_amount_pkr: 5_000_000, allowed_recipients: vec!["ACC-2042".into(), "ACC-6666".into()], ..policy.clone() };
    let looser_json = serde_json::to_string(&looser).unwrap();
    let certified_ph = vc_canonical::action_hash(&serde_json::from_str(&policy_json).unwrap()).unwrap();
    let looser_ph = vc_canonical::action_hash(&serde_json::from_str(&looser_json).unwrap()).unwrap();
    println!("  policy_hash of the test policy: {}", hex::encode(certified_ph));

    // (name, action, policy json, expect approve)
    let cases: Vec<(&str, String, String, bool)> = vec![
        ("allowed transfer", ok_action.into(), policy_json.clone(), true),
        ("same action, keys reordered + spaces", r#"{ "ts":1765020000, "nonce":"a91f3c", "memo":"rent", "amount_pkr":5000, "to":"ACC-2042", "from":"ACC-1001", "type":"transfer" }"#.into(), policy_json.clone(), true),
        ("amount exactly at limit", ok_action.replace("5000", "50000"), policy_json.clone(), true),
        ("amount over limit", ok_action.replace("5000", "50001"), policy_json.clone(), false),
        ("recipient not on allow-list", ok_action.replace("ACC-2042", "ACC-6666"), policy_json.clone(), false),
        ("action type not allowed", ok_action.replace("\"transfer\"", "\"withdraw\""), policy_json.clone(), false),
        ("float amount", ok_action.replace("5000", "5000.0"), policy_json.clone(), false),
        ("zero amount", ok_action.replace("5000", "0"), policy_json.clone(), false),
        ("negative amount", ok_action.replace("5000", "-5"), policy_json.clone(), false),
        ("missing recipient", ok_action.replace(r#""to":"ACC-2042","#, ""), policy_json.clone(), false),
        ("not JSON", "transfer 5000 to ACC-2042".into(), policy_json.clone(), false),
        ("policy keys reordered + spaces (same policy_hash)", ok_action.into(), policy_json_reordered, true),
        ("looser policy, same version (different policy_hash)", ok_action.replace("ACC-2042", "ACC-6666"), looser_json, true),
        ("policy with an unknown field", ok_action.into(), policy_json.replace("{", r#"{"bypass":true,"#), false),
        ("policy missing max_amount_pkr", ok_action.into(), policy_json.replace(r#""max_amount_pkr":50000,"#, ""), false),
        ("policy not JSON", ok_action.into(), "version 3, anything goes".into(), false),
    ];

    let mut failed = 0;
    for (name, action, pol, expect_ok) in &cases {
        let res = run(action, pol, &model);
        let pass = match (&res, expect_ok) {
            (Ok(receipt), true) => {
                let (ah, mh, ph, pv, v): ([u8; 32], [u8; 32], [u8; 32], u32, u8) = receipt.journal.decode().expect("journal layout");
                let want_ah = vc_canonical::action_hash(&serde_json::from_str(action).unwrap()).unwrap();
                let want_mh: [u8; 32] = Sha256::digest(&model).into();
                let want_ph = vc_canonical::action_hash(&serde_json::from_str(pol).unwrap()).unwrap();
                let is_looser = pol.contains("ACC-6666");
                let good = ah == want_ah && mh == want_mh && ph == want_ph && pv == policy.policy_version && v == 1
                    && (ph == certified_ph) != is_looser && (ph == looser_ph) == is_looser
                    && receipt.journal.bytes.len() == 392;
                println!("  {:4} {name}: action_hash {} policy_hash {}{} v{pv} verdict {v} ({} B)",
                    if good { "PASS" } else { "FAIL" }, &hex::encode(ah)[..16], &hex::encode(ph)[..16],
                    if ph == certified_ph { " (=test policy)" } else { " (NOT the test policy)" }, receipt.journal.bytes.len());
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
