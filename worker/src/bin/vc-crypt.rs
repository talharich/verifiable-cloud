//! vc-crypt enc|dec <key_b64> <in file> <out file>
//! Encrypt/decrypt a blob in the shared format: 12-byte random nonce || AES-256-GCM ciphertext+tag
//! (contract addition 7). Used by tests and handy for checking blobs by hand.
use anyhow::{bail, Result};
use vc_worker::crypto;

fn main() -> Result<()> {
    let a: Vec<String> = std::env::args().collect();
    if a.len() != 5 {
        bail!("usage: vc-crypt enc|dec <key_b64> <in file> <out file>");
    }
    let key = crypto::key_from_b64(&a[2])?;
    let data = std::fs::read(&a[3])?;
    let out = match a[1].as_str() {
        "enc" => crypto::encrypt(&key, &data)?,
        "dec" => crypto::decrypt(&key, &data)?,
        m => bail!("mode must be enc or dec, got {m}"),
    };
    std::fs::write(&a[4], out)?;
    Ok(())
}
