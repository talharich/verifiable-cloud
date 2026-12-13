//! Test harness for the fraud_check guest.
//!   RISC0_DEV_MODE=1 cargo run --release      DEV MODE (fake receipts): logic checks, see below
//!   host write-input <weights.json> <test_transactions.json> <out> [count]
//!       writes the guest input (risc0 serde words, little-endian) for the first `count`
//!       transactions (default: all), as the worker expects it.
//!
//! Logic checks: every row of Eisha's test_transactions.json run ALONE (flagged must equal its
//! expected "fixed" verdict), the whole file as one batch (flagged = number of fixed == 1), the
//! journal's model_hash, and rejection of a malformed model / batch.

use methods::{FRAUD_CHECK_ELF, FRAUD_CHECK_ID};
use risc0_zkvm::{default_prover, ExecutorEnv};
use serde::Deserialize;
use sha2::{Digest, Sha256};

const N_FEATURES: usize = 29;


/// Integration issue 15: the test run's log goes next to the results of its mode. Dev mode (fake receipts)
/// -> worker/results/dev/logs/fraud_dev.log; real -> bench/results/logs/fraud_real.log (real proofs only).
static LOG: std::sync::OnceLock<std::sync::Mutex<std::fs::File>> = std::sync::OnceLock::new();
fn open_log(dev: bool) {
    let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let dir = if dev { repo.join("worker/results/dev/logs") } else { repo.join("bench/results/logs") };
    let path = dir.join(if dev { "fraud_dev.log" } else { "fraud_real.log" });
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

#[derive(Deserialize)]
struct Model {
    weights: Vec<i32>,
    bias_s2: i64,
}

#[derive(Deserialize)]
struct Row {
    x: Vec<i32>,
    fixed: u8,
}

fn load<T: for<'a> Deserialize<'a>>(path: &str) -> anyhow::Result<T> {
    Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
}

/// sha256(u32_le(n) || i32_le(w...) || i64_le(bias_s2)) -- contracts addition 11.
fn model_hash(m: &Model) -> [u8; 32] {
    let mut b = (m.weights.len() as u32).to_le_bytes().to_vec();
    for w in &m.weights {
        b.extend_from_slice(&w.to_le_bytes());
    }
    b.extend_from_slice(&m.bias_s2.to_le_bytes());
    Sha256::digest(&b).into()
}

fn flat(rows: &[Row]) -> Vec<i32> {
    rows.iter().flat_map(|r| r.x.iter().copied()).collect()
}

fn input_words(weights: &[i32], bias_s2: i64, txs: &[i32]) -> anyhow::Result<Vec<u32>> {
    let mut w = risc0_zkvm::serde::to_vec(&weights.to_vec())?;
    w.extend(risc0_zkvm::serde::to_vec(&bias_s2)?);
    w.extend(risc0_zkvm::serde::to_vec(&txs.to_vec())?);
    Ok(w)
}

/// Runs the guest; Ok((model_hash, n_transactions, flagged)) or the guest's error.
fn run(weights: &[i32], bias_s2: i64, txs: &[i32]) -> anyhow::Result<([u8; 32], u32, u32)> {
    let env = ExecutorEnv::builder().write_slice(&input_words(weights, bias_s2, txs)?).build()?;
    let info = default_prover().prove(env, FRAUD_CHECK_ELF)?;
    info.receipt.verify(FRAUD_CHECK_ID)?;
    Ok(info.receipt.journal.decode()?)
}

fn write_input(args: &[String]) -> anyhow::Result<()> {
    let (wpath, tpath, out) = match args {
        [w, t, o] | [w, t, o, _] => (w, t, o),
        _ => anyhow::bail!("usage: host write-input <weights.json> <test_transactions.json> <out> [count]"),
    };
    let m: Model = load(wpath)?;
    let rows: Vec<Row> = load(tpath)?;
    let n = match args.get(3) { Some(c) => c.parse::<usize>()?.min(rows.len()), None => rows.len() };
    let words = input_words(&m.weights, m.bias_s2, &flat(&rows[..n]))?;
    let bytes: Vec<u8> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
    std::fs::write(out, &bytes)?;
    let expect = rows[..n].iter().filter(|r| r.fixed == 1).count();
    say!("wrote {} bytes of guest input ({n} transactions, expected flagged {expect}) to {out}", bytes.len());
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
    say!("== fraud_check tests ({})", if dev { "DEV MODE: fake receipts, logic only" } else { "REAL" });
    let dir = env!("CARGO_MANIFEST_DIR");
    let m: Model = load(&format!("{dir}/../weights.json")).expect("weights.json");
    let rows: Vec<Row> = load(&format!("{dir}/../test_transactions.json")).expect("test_transactions.json");
    assert!(m.weights.len() == N_FEATURES && rows.iter().all(|r| r.x.len() == N_FEATURES));
    let mh = model_hash(&m);
    say!("  model_hash of weights.json: {}", hex::encode(mh));
    let mut failed = 0usize;
    let mut checks = 0usize;

    // 1. every row alone
    let mut row_fail = 0;
    for (i, r) in rows.iter().enumerate() {
        match run(&m.weights, m.bias_s2, &r.x) {
            Ok((h, 1, f)) if h == mh && f == r.fixed as u32 => {}
            other => { row_fail += 1; say!("  FAIL row {i}: expected fixed {} got {:?}", r.fixed, other.map(|(_, n, f)| (n, f))); }
        }
    }
    say!("  {} each row alone: {} of {} rows give their expected \"fixed\" verdict", if row_fail == 0 { "PASS" } else { "FAIL" }, rows.len() - row_fail, rows.len());
    checks += 1; failed += (row_fail > 0) as usize;

    // 2. the whole file as one batch
    let want = rows.iter().filter(|r| r.fixed == 1).count() as u32;
    let res = run(&m.weights, m.bias_s2, &flat(&rows));
    let ok = matches!(res, Ok((h, n, f)) if h == mh && n as usize == rows.len() && f == want);
    say!("  {} whole file as one batch: {:?} (expected n {} flagged {want})", if ok { "PASS" } else { "FAIL" }, res.as_ref().map(|(_, n, f)| (n, f)), rows.len());
    checks += 1; failed += !ok as usize;

    // 3. malformed inputs must be rejected (no receipt)
    let bad: Vec<(&str, Vec<i32>, Vec<i32>)> = vec![
        ("28 weights", m.weights[..28].to_vec(), rows[0].x.clone()),
        ("empty batch", m.weights.clone(), vec![]),
        ("batch not a multiple of 29", m.weights.clone(), rows[0].x[..28].to_vec()),
    ];
    for (name, w, t) in bad {
        let r = run(&w, m.bias_s2, &t);
        let ok = matches!(&r, Err(e) if format!("{e:#}").contains("REJECT"));
        say!("  {} {name}: {}", if ok { "PASS" } else { "FAIL" }, if r.is_err() { "rejected, no receipt" } else { "receipt produced" });
        checks += 1; failed += !ok as usize;
    }
    say!("== {} of {} checks passed", checks - failed, checks);
    std::process::exit(if failed == 0 { 0 } else { 1 });
}
