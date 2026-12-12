//! vc-blob get <key> <file> | put <key> <file>
//!
//! Copies one blob between a local file and the blob store the worker would use (same env:
//! BLOB_BACKEND=local|s3, BLOB_DIR or S3_ENDPOINT / S3_BUCKET / AWS_ACCESS_KEY_ID /
//! AWS_SECRET_ACCESS_KEY / S3_REGION). Used by tests/e2e.sh; handy for checking blobs by hand.

use anyhow::{bail, Context, Result};
use vc_worker::blob;

fn main() -> Result<()> {
    let a: Vec<String> = std::env::args().collect();
    if a.len() != 4 {
        bail!("usage: vc-blob get|put <key> <file>");
    }
    let store = blob::from_env()?;
    match a[1].as_str() {
        "get" => std::fs::write(&a[3], store.get(&a[2])?).with_context(|| format!("write {}", a[3]))?,
        "put" => store.put(&a[2], &std::fs::read(&a[3]).with_context(|| format!("read {}", a[3]))?)?,
        c => bail!("unknown command {c:?}; usage: vc-blob get|put <key> <file>"),
    }
    Ok(())
}
