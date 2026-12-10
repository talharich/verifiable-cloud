//! Blob storage. Keys look like `jobs/j_12/seg/3.bin` (contract 2).
//!
//! Only a local-folder backend exists. TODO: MinIO/S3 backend (see MORNING_REPORT.md).

use anyhow::{bail, Context, Result};
use std::path::{Path, PathBuf};

pub trait BlobStore {
    fn get(&self, key: &str) -> Result<Vec<u8>>;
    fn put(&self, key: &str, data: &[u8]) -> Result<()>;
}

/// Stores each key as a file under `root`.
pub struct LocalBlobStore {
    root: PathBuf,
}

impl LocalBlobStore {
    pub fn new(root: impl Into<PathBuf>) -> Result<Self> {
        let root = root.into();
        std::fs::create_dir_all(&root).with_context(|| format!("create blob root {}", root.display()))?;
        Ok(Self { root })
    }

    /// Root folder from env BLOB_DIR, defaulting to `<worker crate>/.blobs`.
    pub fn from_env() -> Result<Self> {
        let root = std::env::var("BLOB_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|_| Path::new(env!("CARGO_MANIFEST_DIR")).join(".blobs"));
        Self::new(root)
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    fn path_for(&self, key: &str) -> Result<PathBuf> {
        if key.is_empty()
            || key.starts_with('/')
            || key.contains('\\')
            || key.split('/').any(|p| p.is_empty() || p == "." || p == "..")
        {
            bail!("invalid blob key {key:?}");
        }
        Ok(self.root.join(key))
    }
}

impl BlobStore for LocalBlobStore {
    fn get(&self, key: &str) -> Result<Vec<u8>> {
        let p = self.path_for(key)?;
        std::fs::read(&p).with_context(|| format!("read blob {key}"))
    }

    fn put(&self, key: &str, data: &[u8]) -> Result<()> {
        let p = self.path_for(key)?;
        if let Some(dir) = p.parent() {
            std::fs::create_dir_all(dir)?;
        }
        // Write to a temp file and rename, so readers never see half a blob.
        let tmp = p.with_extension(format!("tmp.{}", std::process::id()));
        std::fs::write(&tmp, data).with_context(|| format!("write blob {key}"))?;
        std::fs::rename(&tmp, &p)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_key_checks() {
        let dir = std::env::temp_dir().join(format!("vc-blob-test-{}", std::process::id()));
        let s = LocalBlobStore::new(&dir).unwrap();
        s.put("jobs/j_1/seg/0.bin", b"hello").unwrap();
        assert_eq!(s.get("jobs/j_1/seg/0.bin").unwrap(), b"hello");
        assert!(s.put("../escape.bin", b"x").is_err());
        assert!(s.put("/abs.bin", b"x").is_err());
        assert!(s.put("jobs//x.bin", b"x").is_err());
        std::fs::remove_dir_all(dir).ok();
    }
}
