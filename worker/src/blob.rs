//! Blob storage. Keys look like `jobs/j_12/seg/3.bin` (contract 2).
//!
//! Two backends with the same key layout, chosen by env `BLOB_BACKEND` (see [`from_env`]):
//! - `local` (default): key `K` is the file `$BLOB_DIR/K`.
//! - `s3`: key `K` is the object `K` in bucket `$S3_BUCKET` at `$S3_ENDPOINT` (path-style URLs,
//!   so MinIO / SeaweedFS work), credentials from `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`,
//!   region `$S3_REGION` (default us-east-1).

use anyhow::{anyhow, bail, Context, Result};
use std::path::{Path, PathBuf};

pub trait BlobStore: Send + Sync {
    fn get(&self, key: &str) -> Result<Vec<u8>>;
    fn put(&self, key: &str, data: &[u8]) -> Result<()>;
    /// Where the blobs live, for log lines (e.g. `local:/blobs`, `s3:http://minio:9000/vc-blobs`).
    fn describe(&self) -> String;
}

/// Same rule for every backend: `/`-separated, relative, no empty / `.` / `..` parts, no `\`.
pub fn check_key(key: &str) -> Result<()> {
    if key.is_empty()
        || key.starts_with('/')
        || key.contains('\\')
        || key.split('/').any(|p| p.is_empty() || p == "." || p == "..")
    {
        bail!("invalid blob key {key:?}");
    }
    Ok(())
}

/// Backend chosen by `BLOB_BACKEND=local|s3` (default `local`).
pub fn from_env() -> Result<Box<dyn BlobStore>> {
    match std::env::var("BLOB_BACKEND").unwrap_or_default().as_str() {
        "" | "local" => Ok(Box::new(LocalBlobStore::from_env()?)),
        "s3" => Ok(Box::new(S3BlobStore::from_env()?)),
        other => bail!("BLOB_BACKEND={other:?}: expected local or s3"),
    }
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
        check_key(key)?;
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

    fn describe(&self) -> String {
        format!("local:{}", self.root.display())
    }
}

/// Stores each key as an object of the same name in one S3 bucket. A PUT is atomic on S3/MinIO,
/// so readers never see half a blob either.
pub struct S3BlobStore {
    bucket: Box<s3::Bucket>,
    endpoint: String,
}

/// Required env var, with a clear error naming it.
fn env_req(name: &str) -> Result<String> {
    match std::env::var(name) {
        Ok(v) if !v.is_empty() => Ok(v),
        _ => bail!("BLOB_BACKEND=s3 needs env {name}"),
    }
}

impl S3BlobStore {
    pub fn new(endpoint: &str, bucket: &str, region: &str, access_key: &str, secret_key: &str, session_token: Option<&str>) -> Result<Self> {
        let region = s3::Region::Custom { region: region.to_string(), endpoint: endpoint.trim_end_matches('/').to_string() };
        let creds = s3::creds::Credentials::new(Some(access_key), Some(secret_key), None, session_token, None)
            .map_err(|e| anyhow!("S3 credentials: {e}"))?;
        let bucket = s3::Bucket::new(bucket, region, creds)
            .map_err(|e| anyhow!("S3 bucket {bucket}: {e}"))?
            .with_path_style();
        Ok(Self { bucket, endpoint: endpoint.trim_end_matches('/').to_string() })
    }

    /// S3_ENDPOINT, S3_BUCKET, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY (required); S3_REGION (default us-east-1);
    /// AWS_SESSION_TOKEN (optional: temporary credentials, e.g. from STS AssumeRole).
    pub fn from_env() -> Result<Self> {
        let region = std::env::var("S3_REGION").ok().filter(|s| !s.is_empty()).unwrap_or_else(|| "us-east-1".into());
        Self::new(
            &env_req("S3_ENDPOINT")?,
            &env_req("S3_BUCKET")?,
            &region,
            &env_req("AWS_ACCESS_KEY_ID")?,
            &env_req("AWS_SECRET_ACCESS_KEY")?,
            std::env::var("AWS_SESSION_TOKEN").ok().filter(|s| !s.is_empty()).as_deref(),
        )
    }
}

impl BlobStore for S3BlobStore {
    fn get(&self, key: &str) -> Result<Vec<u8>> {
        check_key(key)?;
        // fail-on-err: any non-2xx status (404 included) is an Err.
        let r = self.bucket.get_object(key).map_err(|e| anyhow!("read blob {key} from {}: {e}", self.describe()))?;
        Ok(r.bytes().to_vec())
    }

    fn put(&self, key: &str, data: &[u8]) -> Result<()> {
        check_key(key)?;
        self.bucket
            .put_object(key, data)
            .map_err(|e| anyhow!("write blob {key} to {}: {e}", self.describe()))?;
        Ok(())
    }

    fn describe(&self) -> String {
        format!("s3:{}/{}", self.endpoint, self.bucket.name())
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

    #[test]
    fn s3_key_checks_happen_before_any_request() {
        // Unroutable endpoint: if a check were skipped the call would fail differently (connect error).
        let s = S3BlobStore::new("http://127.0.0.1:1", "b", "us-east-1", "k", "s", None).unwrap();
        for bad in ["../escape.bin", "/abs.bin", "jobs//x.bin", "a\\b"] {
            let e = s.put(bad, b"x").unwrap_err().to_string();
            assert!(e.contains("invalid blob key"), "{bad}: {e}");
        }
        assert_eq!(s.describe(), "s3:http://127.0.0.1:1/b");
    }

    /// Runs only when S3_TEST_ENDPOINT etc. are set (a real MinIO): put, get, overwrite, missing key.
    #[test]
    fn s3_roundtrip_if_configured() {
        let Ok(ep) = std::env::var("S3_TEST_ENDPOINT") else { return };
        let s = S3BlobStore::new(
            &ep,
            &std::env::var("S3_TEST_BUCKET").unwrap(),
            "us-east-1",
            &std::env::var("AWS_ACCESS_KEY_ID").unwrap(),
            &std::env::var("AWS_SECRET_ACCESS_KEY").unwrap(),
            std::env::var("AWS_SESSION_TOKEN").ok().filter(|s| !s.is_empty()).as_deref(),
        )
        .unwrap();
        let k = format!("test/{}/a.bin", std::process::id());
        let big: Vec<u8> = (0..3_000_000u32).map(|i| (i * 7) as u8).collect();
        s.put(&k, &big).unwrap();
        assert_eq!(s.get(&k).unwrap(), big);
        s.put(&k, b"second").unwrap();
        assert_eq!(s.get(&k).unwrap(), b"second");
        assert!(s.get(&format!("test/{}/missing.bin", std::process::id())).is_err());
    }
}
