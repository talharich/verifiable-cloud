//! vc-verify <receipt file> --program <name> [--programs <programs.json>] [--json]
//!
//! Receipt file = bincode-serialized risc0_zkvm::Receipt (what the worker's finalize task saves).
//! Prints VALID or INVALID plus the decoded public output (journal).
//! Exit code: 0 valid, 1 invalid, 2 usage/setup error.
//! With RISC0_DEV_MODE=1 set, risc0 also accepts dev-mode FAKE receipts; a warning is printed.

use anyhow::{anyhow, Context, Result};
use std::path::PathBuf;
use vc_worker::programs;

/// Decode the journal for programs whose output layout we know. Others: hex only.
fn decode(program: &str, journal: &risc0_zkvm::Journal) -> serde_json::Value {
    match program {
        "hash_loop" => match journal.decode::<(u32, [u8; 32])>() {
            Ok((loops, h)) => serde_json::json!({"loops": loops, "hash": hex::encode(h)}),
            Err(e) => serde_json::json!({"decode_error": e.to_string()}),
        },
        // Safety journal (contracts addition 8): (action_hash [u8;32], model_hash [u8;32],
        // policy_hash [u8;32], policy_version u32, verdict u8)
        "agent_safety_check" => match journal.decode::<([u8; 32], [u8; 32], [u8; 32], u32, u8)>() {
            Ok((a, m, p, pv, v)) => serde_json::json!({"action_hash": hex::encode(a), "model_hash": hex::encode(m),
                "policy_hash": hex::encode(p), "policy_version": pv, "verdict": v, "approve": v == 1}),
            Err(e) => serde_json::json!({"decode_error": e.to_string()}),
        },
        // Fraud journal (contracts addition 11): (model_hash [u8;32], n_transactions u32, flagged u32)
        "fraud_check" => match journal.decode::<([u8; 32], u32, u32)>() {
            Ok((m, n, f)) => serde_json::json!({"model_hash": hex::encode(m), "transactions": n, "flagged": f}),
            Err(e) => serde_json::json!({"decode_error": e.to_string()}),
        },
        _ => serde_json::Value::Null,
    }
}

fn run() -> Result<(bool, serde_json::Value)> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut file = None;
    let mut program = None;
    let mut pj = programs::default_path();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--program" => { program = args.get(i + 1).cloned(); i += 1; }
            "--programs" => { pj = PathBuf::from(args.get(i + 1).ok_or_else(|| anyhow!("--programs needs a path"))?); i += 1; }
            "--json" => {}
            a if file.is_none() && !a.starts_with("--") => file = Some(a.to_string()),
            a => return Err(anyhow!("unexpected argument {a}")),
        }
        i += 1;
    }
    let file = file.ok_or_else(|| anyhow!("usage: vc-verify <receipt file> --program <name> [--programs file] [--json]"))?;
    let program = program.ok_or_else(|| anyhow!("--program <name> is required"))?;
    let entry = programs::load_entries(&pj)?
        .into_iter()
        .find(|e| e.name == program)
        .ok_or_else(|| anyhow!("program {program:?} not in {}", pj.display()))?;
    let image_id = programs::parse_image_id(&entry.image_id)?;

    let bytes = std::fs::read(&file).with_context(|| format!("read {file}"))?;
    let mut out = serde_json::json!({"program": program, "image_id": entry.image_id, "receipt": file,
        "dev_mode_verifier": vc_worker::zk::dev_mode()});
    let receipt: risc0_zkvm::Receipt = match bincode::deserialize(&bytes) {
        Ok(r) => r,
        Err(e) => {
            out["valid"] = false.into();
            out["error"] = format!("not a receipt: {e}").into();
            return Ok((false, out));
        }
    };
    out["journal_hex"] = hex::encode(&receipt.journal.bytes).into();
    out["output"] = decode(&program, &receipt.journal);
    out["receipt_kind"] = match &receipt.inner {
        risc0_zkvm::InnerReceipt::Composite(_) => "composite",
        risc0_zkvm::InnerReceipt::Succinct(_) => "succinct",
        risc0_zkvm::InnerReceipt::Groth16(_) => "groth16",
        risc0_zkvm::InnerReceipt::Fake(_) => "FAKE (dev mode)",
        _ => "unknown",
    }.into();
    match receipt.verify(image_id) {
        Ok(()) => { out["valid"] = true.into(); Ok((true, out)) }
        Err(e) => { out["valid"] = false.into(); out["error"] = e.to_string().into(); Ok((false, out)) }
    }
}

fn main() {
    let json = std::env::args().any(|a| a == "--json");
    match run() {
        Ok((valid, out)) => {
            if json {
                println!("{}", out);
            } else {
                if out["dev_mode_verifier"] == true {
                    eprintln!("WARNING: RISC0_DEV_MODE is set: dev-mode FAKE receipts are accepted.");
                }
                println!("{}", if valid { "VALID" } else { "INVALID" });
                println!("program : {}", out["program"].as_str().unwrap_or(""));
                println!("kind    : {}", out["receipt_kind"].as_str().unwrap_or("-"));
                if let Some(e) = out.get("error") { println!("reason  : {}", e.as_str().unwrap_or("")); }
                // An invalid receipt's journal proves nothing: label it so nobody trusts it.
                let tag = if valid { "" } else { " (UNVERIFIED, do not trust)" };
                if !out["output"].is_null() { println!("output  : {}{tag}", out["output"]); }
                if let Some(j) = out.get("journal_hex") { println!("journal : {}{tag}", j.as_str().unwrap_or("")); }
            }
            std::process::exit(if valid { 0 } else { 1 });
        }
        Err(e) => {
            if json { println!("{}", serde_json::json!({"valid": false, "error": format!("{e:#}")})); }
            else { eprintln!("error: {e:#}"); }
            std::process::exit(2);
        }
    }
}
