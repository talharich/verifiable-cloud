//! Reads one JSON value on stdin, prints "<canonical bytes as hex> <sha256 hex>".
//! On error prints "ERROR <reason>" and exits 1. Used by the Python cross-check test.
//!
//! `vc-canonical safety-model <weights.json> [text...]`: prints the safety model_hash (hex) of
//! the file's "weights" and "bias_s" (contracts addition 10), then for each text one line
//! "<score> <injection true|false>".
use std::io::Read;

fn safety_model(args: &[String]) -> Result<(), String> {
    let path = args.first().ok_or("usage: vc-canonical safety-model <weights.json> [text...]")?;
    let v: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    let weights: Vec<i32> = serde_json::from_value(v["weights"].clone()).map_err(|e| format!("weights: {e}"))?;
    let bias: i32 = serde_json::from_value(v["bias_s"].clone()).map_err(|e| format!("bias_s: {e}"))?;
    let hex = |x: &[u8]| x.iter().map(|b| format!("{b:02x}")).collect::<String>();
    println!("{}", hex(&vc_canonical::safety::model_hash(&weights, bias)));
    for t in &args[1..] {
        let s = vc_canonical::safety::score(t, &weights, bias).ok_or("weights must have 4096 entries")?;
        println!("{s} {}", vc_canonical::safety::is_injection(s));
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("safety-model") {
        if let Err(e) = safety_model(&args[1..]) {
            println!("ERROR {e}");
            std::process::exit(1);
        }
        return;
    }
    let mut s = String::new();
    if let Err(e) = std::io::stdin().read_to_string(&mut s) {
        println!("ERROR stdin: {e}");
        std::process::exit(1);
    }
    match vc_canonical::canonical_bytes_from_str(&s) {
        Ok(b) => {
            use sha2::{Digest, Sha256};
            let h = Sha256::digest(&b);
            let hex = |x: &[u8]| x.iter().map(|b| format!("{b:02x}")).collect::<String>();
            println!("{} {}", hex(&b), hex(&h));
        }
        Err(e) => {
            println!("ERROR {e}");
            std::process::exit(1);
        }
    }
}
