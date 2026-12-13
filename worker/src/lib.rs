//! Shared code for the verifiable-cloud worker binaries.
//!
//! - `blob`: blob storage, local folder or S3/MinIO (env BLOB_BACKEND).
//! - `crypto`: AES-256-GCM segment encryption with the per-job key.
//! - `programs`: programs.json registry (program name -> ELF path + image ID).
//! - `zk`: the split -> prove -> lift -> join -> finalize steps on risc0-zkvm 3.1.0.

pub mod blob;
pub mod crypto;
pub mod programs;
pub mod zk;

/// Seconds since the Unix epoch, as a float (contract 3 `started_at` / `ended_at`).
pub fn now_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Peak resident memory in MB: max of RUSAGE_SELF and RUSAGE_CHILDREN (Linux reports KB).
pub fn peak_ram_mb() -> f64 {
    fn maxrss_kb(who: libc::c_int) -> i64 {
        let mut ru: libc::rusage = unsafe { std::mem::zeroed() };
        if unsafe { libc::getrusage(who, &mut ru) } == 0 {
            ru.ru_maxrss as i64
        } else {
            0
        }
    }
    maxrss_kb(libc::RUSAGE_SELF).max(maxrss_kb(libc::RUSAGE_CHILDREN)) as f64 / 1024.0
}

/// Where a measurement tool writes its rows (integration issue 15): `bench/results/` holds REAL proofs
/// only; anything made in dev mode (fake receipts) goes to `worker/results/dev/` (same file names).
pub fn results_dir(dev: bool) -> std::path::PathBuf {
    let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("..");
    if dev { repo.join("worker/results/dev") } else { repo.join("bench/results") }
}
