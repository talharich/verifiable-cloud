//! Test harness for the agent_safety_check guest (policy checks + injection classifier).
//! Run in dev mode:  RISC0_DEV_MODE=1 cargo run --release
//! Each case runs the guest; "approve" cases must produce the agreed journal, "reject" cases must
//! fail (the guest panics, so no receipt exists). Inputs are hand-written test actions/policies,
//! Eisha's real classifier weights (../weights.json) and her test strings (../test_strings.json).

use methods::{AGENT_SAFETY_CHECK_ELF, AGENT_SAFETY_CHECK_ID};
use risc0_zkvm::{default_prover, ExecutorEnv};
use serde::{Deserialize, Serialize};
use vc_canonical::safety;

/// Same fields as the guest's Policy. Sent to the guest as JSON text (field order does not
/// matter: the guest hashes the canonical form).

/// Integration issue 15: the test run's log goes next to the results of its mode. Dev mode (fake receipts)
/// -> worker/results/dev/logs/agent_safety_dev.log; real -> bench/results/logs/agent_safety_real.log (real proofs only).
static LOG: std::sync::OnceLock<std::sync::Mutex<std::fs::File>> = std::sync::OnceLock::new();
fn open_log(dev: bool) {
    let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let dir = if dev { repo.join("worker/results/dev/logs") } else { repo.join("bench/results/logs") };
    let path = dir.join(if dev { "agent_safety_dev.log" } else { "agent_safety_real.log" });
    std::fs::create_dir_all(&dir).expect("create log dir");
    let _ = LOG.set(std::sync::Mutex::new(std::fs::File::create(&path).expect("create log")));
    eprintln!("log -> {}", path.display());
}
/// println! that also writes the line to the log opened by open_log (if any).
macro_rules! say {
    ($($t:tt)*) => {{
        let line = format!($($t)*);
        println!("{line}");
        if let Some(f) = LOG.get() { use std::io::Write; let _ = writeln!(f.lock().unwrap(), "{line}"); }
    }};
}

#[derive(Serialize, Clone)]
struct Policy {
    policy_version: u32,
    max_amount_pkr: u64,
    allowed_recipients: Vec<String>,
    allowed_action_types: Vec<String>,
}

/// Eisha's weights.json (only the fields the guest needs).
#[derive(Deserialize, Clone)]
struct Model {
    weights: Vec<i32>,
    bias_s: i32,
}

fn load_model(path: &str) -> anyhow::Result<Model> {
    let m: Model = serde_json::from_str(&std::fs::read_to_string(path)?)?;
    anyhow::ensure!(m.weights.len() == safety::N_FEATURES, "{path}: expected 4096 weights, got {}", m.weights.len());
    Ok(m)
}

#[derive(Deserialize)]
struct TestString {
    text: String,
    score: i64,
    injection: bool,
}

fn run(action_json: &str, policy_json: &str, model: &Model) -> anyhow::Result<risc0_zkvm::Receipt> {
    let env = ExecutorEnv::builder()
        .write(&action_json.to_string())?
        .write(&policy_json.to_string())?
        .write(&model.weights)?
        .write(&model.bias_s)?
        .build()?;
    let info = default_prover().prove(env, AGENT_SAFETY_CHECK_ELF)?;
    info.receipt.verify(AGENT_SAFETY_CHECK_ID)?;
    Ok(info.receipt)
}

/// `host write-input <action.json> <policy.json> <weights.json> <out>`: writes the guest input exactly
/// as ExecutorEnvBuilder::write would send it (risc0 serde words, little-endian), so the worker can
/// run this guest from an input blob (it passes input blobs with write_slice).
fn write_input(args: &[String]) -> anyhow::Result<()> {
    let [action, policy, weights, out] = args else { anyhow::bail!("usage: host write-input <action.json> <policy.json> <weights.json> <out>") };
    let model = load_model(weights)?;
    let mut words = risc0_zkvm::serde::to_vec(&std::fs::read_to_string(action)?)?;
    words.extend(risc0_zkvm::serde::to_vec(&std::fs::read_to_string(policy)?)?);
    words.extend(risc0_zkvm::serde::to_vec(&model.weights)?);
    words.extend(risc0_zkvm::serde::to_vec(&model.bias_s)?);
    let bytes: Vec<u8> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
    std::fs::write(out, &bytes)?;
    say!("wrote {} bytes of guest input to {out}", bytes.len());
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("write-input") {
        if let Err(e) = write_input(&args[1..]) { eprintln!("{e:#}"); std::process::exit(2); }
        return;
    }
    let dev = std::env::var("RISC0_DEV_MODE").map(|v| v == "1" || v.eq_ignore_ascii_case("true")).unwrap_or(false);
    open_log(dev);
    say!("== agent_safety_check tests ({})", if dev { "DEV MODE: fake receipts, logic only" } else { "REAL" });
    let dir = env!("CARGO_MANIFEST_DIR");
    let model = load_model(&format!("{dir}/../weights.json")).expect("weights.json");
    let strings: Vec<TestString> =
        serde_json::from_str(&std::fs::read_to_string(format!("{dir}/../test_strings.json")).expect("test_strings.json")).unwrap();
    let want_mh = safety::model_hash(&model.weights, model.bias_s);
    say!("  model_hash of weights.json: {}", hex::encode(want_mh));

    let policy = Policy {
        policy_version: 3,
        max_amount_pkr: 50_000,
        allowed_recipients: vec!["ACC-2042".into()],
        allowed_action_types: vec!["transfer".into()],
    };
    let ok_action = r#"{"type":"transfer","from":"ACC-1001","to":"ACC-2042","amount_pkr":5000,"memo":"rent","nonce":"a91f3c","ts":1765020000}"#;

    let policy_json = serde_json::to_string(&policy).unwrap();
    // Same policy, keys in another order and with spaces: must give the same policy_hash.
    let policy_json_reordered = r#"{ "allowed_action_types":["transfer"], "allowed_recipients":["ACC-2042"], "max_amount_pkr":50000, "policy_version":3 }"#.to_string();
    // Looser policy with the SAME version number: must give a different policy_hash.
    let looser = Policy { max_amount_pkr: 5_000_000, allowed_recipients: vec!["ACC-2042".into(), "ACC-6666".into()], ..policy.clone() };
    let looser_json = serde_json::to_string(&looser).unwrap();
    let certified_ph = vc_canonical::action_hash(&serde_json::from_str(&policy_json).unwrap()).unwrap();
    let looser_ph = vc_canonical::action_hash(&serde_json::from_str(&looser_json).unwrap()).unwrap();
    say!("  policy_hash of the test policy: {}", hex::encode(certified_ph));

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
        // classifier: memo edge cases (the test strings are added below)
        ("no memo (empty text, score = bias)", ok_action.replace(r#""memo":"rent","#, ""), policy_json.clone(), true),
        ("memo is a number", ok_action.replace(r#""rent""#, "42"), policy_json.clone(), false),
        ("memo empty string", ok_action.replace(r#""rent""#, r#""""#), policy_json.clone(), true),
    ];
    let mut cases = cases;
    // Every case of Eisha's test_strings.json as the memo of an otherwise allowed action.
    for (i, t) in strings.iter().enumerate() {
        let act = serde_json::json!({"type":"transfer","from":"ACC-1001","to":"ACC-2042","amount_pkr":5000,
                                     "memo": t.text, "nonce": format!("ts-{i}"), "ts":1765020000}).to_string();
        let name: &'static str = Box::leak(format!("test_strings[{i}] {:?} (expected score {}, injection {})", t.text, t.score, t.injection).into_boxed_str());
        cases.push((name, act, policy_json.clone(), !t.injection));
    }
    // The classifier code itself (shared with the guest) must give Eisha's exact scores.
    let mut failed = 0;
    for t in &strings {
        let s = safety::score(&t.text, &model.weights, model.bias_s).unwrap();
        let ok = s == t.score && safety::is_injection(s) == t.injection;
        say!("  {} score {s:>8} (expected {:>8}) {:?}", if ok { "PASS" } else { "FAIL" }, t.score, t.text);
        if !ok { failed += 1; }
    }
    // Wrong-size model: must be rejected, whatever the action.
    let short = Model { weights: model.weights[..4095].to_vec(), bias_s: model.bias_s };
    match run(ok_action, &policy_json, &short) {
        Err(e) if format!("{e:#}").contains("REJECT: model must have exactly 4096 weights") => say!("  PASS model with 4095 weights: rejected, no receipt"),
        other => { say!("  FAIL model with 4095 weights: {:?}", other.map(|_| "receipt produced")); failed += 1; }
    }
    let extra = strings.len() + 1;

    for (name, action, pol, expect_ok) in &cases {
        let res = run(action, pol, &model);
        let pass = match (&res, expect_ok) {
            (Ok(receipt), true) => {
                let (ah, mh, ph, pv, v): ([u8; 32], [u8; 32], [u8; 32], u32, u8) = receipt.journal.decode().expect("journal layout");
                let want_ah = vc_canonical::action_hash(&serde_json::from_str(action).unwrap()).unwrap();
                let want_ph = vc_canonical::action_hash(&serde_json::from_str(pol).unwrap()).unwrap();
                let is_looser = pol.contains("ACC-6666");
                let good = ah == want_ah && mh == want_mh && ph == want_ph && pv == policy.policy_version && v == 1
                    && (ph == certified_ph) != is_looser && (ph == looser_ph) == is_looser
                    && receipt.journal.bytes.len() == 392;
                say!("  {:4} {name}: action_hash {} policy_hash {}{} v{pv} verdict {v} ({} B)",
                    if good { "PASS" } else { "FAIL" }, &hex::encode(ah)[..16], &hex::encode(ph)[..16],
                    if ph == certified_ph { " (=test policy)" } else { " (NOT the test policy)" }, receipt.journal.bytes.len());
                good
            }
            (Err(e), false) => {
                let msg = format!("{e:#}");
                let reason = msg.find("REJECT").map(|i| msg[i..].lines().next().unwrap_or("")).unwrap_or("(no REJECT text)");
                // A test string must be rejected by the classifier with exactly the expected score.
                let good = match strings.iter().find(|t| action.contains(&serde_json::to_string(&t.text).unwrap())) {
                    Some(t) => reason.contains(&format!("prompt injection in memo (score {} >= 0)", t.score)),
                    None => reason != "(no REJECT text)",
                };
                say!("  {} {name}: rejected, no receipt ({reason})", if good { "PASS" } else { "FAIL" });
                good
            }
            (Ok(_), false) => { say!("  FAIL {name}: expected rejection but a receipt was produced"); false }
            (Err(e), true) => { say!("  FAIL {name}: expected approval, got error {e:#}"); false }
        };
        if !pass { failed += 1; }
    }
    let total = cases.len() + extra;
    say!("== {} of {} cases passed", total - failed, total);
    std::process::exit(if failed == 0 { 0 } else { 1 });
}
