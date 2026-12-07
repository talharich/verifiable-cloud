//! Reads one JSON value on stdin, prints "<canonical bytes as hex> <sha256 hex>".
//! On error prints "ERROR <reason>" and exits 1. Used by the Python cross-check test.
use std::io::Read;

fn main() {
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
