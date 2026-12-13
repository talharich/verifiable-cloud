//! vc-worker --pool <name> [--id <worker_id>]
//!
//! Blocks on Redis list q:<pool>, runs contract-2 task messages, reports contract-3 results to
//! CONTROL_URL/tasks/{task_id}/done, and keeps a contract-4 heartbeat at worker:<id>
//! (SET every 5 s, 15 s expiry). SIGTERM/SIGINT: finish the current task, report it,
//! delete the heartbeat key, exit 0.
//!
//! Taking a task (integration issue 8): BLMOVE q:<pool> -> processing:<worker_id>, so the message is
//! never held only in this process's memory, then the busy heartbeat (with task_id) is written at
//! once, not at the next 5 s tick. The message is removed from processing:<worker_id> after the
//! result is reported. At startup the worker puts back on q:<pool> anything a previous run with
//! the same id left in processing:<worker_id>.
//!
//! Env: CONTROL_URL (required), REDIS_URL (default redis://127.0.0.1:6379/),
//!      BLOB_BACKEND (local|s3) + BLOB_DIR or S3_*, PROGRAMS_JSON, WORKER_ID, RISC0_DEV_MODE.
//!      See worker/README.md.
//!
//! Contract additions 5-7 (docs/contracts.md) and worker conventions:
//! - execute: input blob = raw guest input bytes; encrypted (nonce || AES-256-GCM) whenever
//!   enc_key_b64 is present. Chunk size = optional task field `segment_po2`, default 19.
//!   Segments go to <pool>/jobs/<job_id>/seg/<i>.bin (encrypted when a key is present), the journal
//!   to <pool>/jobs/<job_id>/journal.bin (plaintext: it is the public output). <pool> is the task's
//!   pool field (contracts addition 12, integration issue 16); keys given in the task are used as given.
//! - a non-public pool refuses execute/prove tasks without enc_key_b64.
//! - prove: if the segment is the last one (claim exit code Halted), the journal is attached
//!   from <pool>/jobs/<job_id>/journal.bin before lifting.
//! - finalize: input_key = root (fully joined) receipt; journal from <pool>/jobs/<job_id>/journal.bin.

use anyhow::{anyhow, bail, Context, Result};
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use vc_worker::blob::{self, BlobStore};
use vc_worker::{crypto, now_secs, programs, zk};

/// Contract 2 task message. Unused fields are left out by the control plane.
#[derive(Debug, Deserialize)]
struct Task {
    task_id: String,
    job_id: String,
    kind: String,
    pool: String,
    program: String,
    input_key: Option<String>,
    segment_key: Option<String>,
    left_key: Option<String>,
    right_key: Option<String>,
    output_key: Option<String>,
    enc_key_b64: Option<String>,
    /// Contract addition 6: optional on execute, default 19.
    segment_po2: Option<u32>,
}

/// Contract 3 task result.
#[derive(Debug, Serialize)]
struct TaskResult {
    task_id: String,
    status: &'static str,
    worker_id: String,
    pool: String,
    started_at: f64,
    ended_at: f64,
    output_key: Option<String>,
    segments: Option<usize>,
    cycles: Option<u64>,
    error: Option<String>,
    /// Contract addition 9: true when this worker runs with RISC0_DEV_MODE (fake receipts).
    dev_mode: bool,
    /// Contract addition 13 (issue 18): Some(true) when the output already existed and checked out, so the
    /// work was skipped. Left out otherwise.
    #[serde(skip_serializing_if = "Option::is_none")]
    skipped_existing: Option<bool>,
}

/// Contract 4 heartbeat.
#[derive(Debug, Serialize, Clone)]
struct Heartbeat {
    worker_id: String,
    pool: String,
    state: &'static str,
    task_id: Option<String>,
}

/// Contract addition 6: execute uses this when the task has no segment_po2.
const DEFAULT_SEGMENT_PO2: u32 = 19;

struct Outcome {
    output_key: Option<String>,
    segments: Option<usize>,
    cycles: Option<u64>,
    skipped_existing: bool,
}

impl Outcome {
    fn wrote(key: &str) -> Self {
        Outcome { output_key: Some(key.to_string()), segments: None, cycles: None, skipped_existing: false }
    }
    fn skipped(key: &str) -> Self {
        Outcome { skipped_existing: true, ..Self::wrote(key) }
    }
}

struct Worker {
    id: String,
    pool: String,
    blobs: Box<dyn BlobStore>,
    programs_json: std::path::PathBuf,
    prover: std::rc::Rc<dyn risc0_zkvm::ProverServer>,
}

fn log(msg: impl AsRef<str>) {
    println!("[{:.3}] {}", now_secs(), msg.as_ref());
}

fn need<'a>(v: &'a Option<String>, name: &str, kind: &str) -> Result<&'a str> {
    v.as_deref().ok_or_else(|| anyhow!("{kind} task is missing {name}"))
}

impl Worker {
    fn key(&self, t: &Task) -> Result<Option<[u8; 32]>> {
        match &t.enc_key_b64 {
            Some(k) => Ok(Some(crypto::key_from_b64(k)?)),
            None if t.pool != "public" && matches!(t.kind.as_str(), "execute" | "prove") => {
                bail!("pool {:?} is not public but the task has no enc_key_b64; refusing to handle plaintext segments", t.pool)
            }
            None => Ok(None),
        }
    }

    /// Contracts addition 12 (integration issue 16): every key the worker builds itself starts with the
    /// task's pool, `<pool>/jobs/<job_id>/`, so storage access can be limited per pool by key prefix.
    fn job_prefix(t: &Task) -> Result<String> {
        let ok = |s: &str| !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
        if !ok(&t.pool) {
            bail!("task pool {:?} is not a plain name (a-z, 0-9, _ or -); refusing to build storage keys from it", t.pool);
        }
        if !ok(&t.job_id) {
            bail!("task job_id {:?} is not a plain name (a-z, 0-9, _ or -); refusing to build storage keys from it", t.job_id);
        }
        Ok(format!("{}/jobs/{}/", t.pool, t.job_id))
    }

    fn journal_key(t: &Task) -> Result<String> {
        Ok(format!("{}journal.bin", Self::job_prefix(t)?))
    }

    /// Integration issue 18: the same task can run twice (BLMOVE + the watchdog's requeue). If `out` already
    /// exists and `check` accepts it, the work is skipped. Missing or unreadable: do the work. Present but not
    /// valid (corrupt, another segment's, a dev-mode receipt on a real worker...): do the work and overwrite it.
    fn existing_ok(&self, out: &str, check: impl FnOnce(&[u8]) -> Result<()>) -> bool {
        let t0 = std::time::Instant::now();
        let Ok(bytes) = self.blobs.get(out) else { return false };
        match check(&bytes) {
            Ok(()) => {
                log(format!("  {out} already exists and is valid (checked in {:.3}s): skipping the work", t0.elapsed().as_secs_f64()));
                true
            }
            Err(e) => {
                log(format!("  {out} exists but is not valid ({e:#}): doing the work again and overwriting it"));
                false
            }
        }
    }

    fn run(&self, t: &Task) -> Result<Outcome> {
        Self::job_prefix(t)?; // refuse a bad pool / job_id before any work, not after a long prove
        match t.kind.as_str() {
            "execute" => self.execute(t),
            "prove" => self.prove(t),
            "join" => self.join(t),
            "finalize" => self.finalize(t),
            k => bail!("unknown task kind {k:?}"),
        }
    }

    fn execute(&self, t: &Task) -> Result<Outcome> {
        let key = self.key(t)?;
        let prog = programs::load(&self.programs_json, &t.program)?;
        let input = self.blobs.get(need(&t.input_key, "input_key", "execute")?)?;
        let input = match &key {
            Some(key) => crypto::decrypt(key, &input).context("decrypt job input")?,
            None => input,
        };
        let po2 = t.segment_po2.unwrap_or(DEFAULT_SEGMENT_PO2);
        let prefix = Self::job_prefix(t)?;
        let blobs = self.blobs.as_ref();
        let summary = zk::execute(&prog.elf, &input, po2, |seg| {
            let k = format!("{prefix}seg/{}.bin", seg.index);
            let bytes = bincode::serialize(&seg)?;
            let bytes = match &key {
                Some(key) => crypto::encrypt(key, &bytes)?,
                None => bytes,
            };
            blobs.put(&k, &bytes)
        })?;
        self.blobs.put(&Self::journal_key(t)?, &summary.journal)?;
        log(format!("  execute: {} segments, {} cycles ({} user), journal {} B, encrypted={}", summary.segments, summary.total_cycles, summary.user_cycles, summary.journal.len(), key.is_some()));
        Ok(Outcome {
            output_key: Some(t.output_key.clone().unwrap_or_else(|| format!("{prefix}seg/"))),
            segments: Some(summary.segments),
            cycles: Some(summary.total_cycles),
            skipped_existing: false,
        })
    }

    fn prove(&self, t: &Task) -> Result<Outcome> {
        let key = self.key(t)?;
        let out = need(&t.output_key, "output_key", "prove")?;
        let raw = self.blobs.get(need(&t.segment_key, "segment_key", "prove")?)?;
        let raw = match &key {
            Some(key) => crypto::decrypt(key, &raw)?,
            None => raw,
        };
        if self.existing_ok(out, |b| zk::check_segment_receipt(&raw, &bincode::deserialize::<zk::Succinct>(b)?)) {
            return Ok(Outcome::skipped(out));
        }
        let seg: risc0_zkvm::Segment = bincode::deserialize(&raw).context("segment blob is not a Segment")?;
        let mut sr = zk::prove_segment(self.prover.as_ref(), &seg)?;
        if zk::is_final_segment(&sr) {
            let journal = self.blobs.get(&Self::journal_key(t)?)?;
            zk::attach_journal(&mut sr, &journal)?;
        }
        let lifted = zk::lift(self.prover.as_ref(), &sr)?;
        self.blobs.put(out, &bincode::serialize(&lifted)?)?;
        Ok(Outcome::wrote(out))
    }

    fn join(&self, t: &Task) -> Result<Outcome> {
        let out = need(&t.output_key, "output_key", "join")?;
        let a: zk::Succinct = bincode::deserialize(&self.blobs.get(need(&t.left_key, "left_key", "join")?)?)?;
        let b: zk::Succinct = bincode::deserialize(&self.blobs.get(need(&t.right_key, "right_key", "join")?)?)?;
        if self.existing_ok(out, |r| zk::check_join_receipt(&a, &b, &bincode::deserialize::<zk::Succinct>(r)?)) {
            return Ok(Outcome::skipped(out));
        }
        let j = zk::join(self.prover.as_ref(), &a, &b)?;
        self.blobs.put(out, &bincode::serialize(&j)?)?;
        Ok(Outcome::wrote(out))
    }

    fn finalize(&self, t: &Task) -> Result<Outcome> {
        let out = need(&t.output_key, "output_key", "finalize")?;
        let entry = programs::load_entries(&self.programs_json)?
            .into_iter()
            .find(|e| e.name == t.program)
            .ok_or_else(|| anyhow!("program {:?} not in programs.json", t.program))?;
        let image_id = programs::parse_image_id(&entry.image_id)?;
        let journal = self.blobs.get(&Self::journal_key(t)?)?;
        // Checked before reading the root: once a job is done the control plane may have deleted it.
        if self.existing_ok(out, |r| zk::check_final_receipt(&bincode::deserialize::<risc0_zkvm::Receipt>(r)?, &journal, image_id)) {
            return Ok(Outcome::skipped(out));
        }
        let root: zk::Succinct = bincode::deserialize(&self.blobs.get(need(&t.input_key, "input_key", "finalize")?)?)?;
        let receipt = zk::finalize(root, journal, image_id)?;
        self.blobs.put(out, &bincode::serialize(&receipt)?)?;
        log("  finalize: receipt verified against image ID");
        Ok(Outcome::wrote(out))
    }
}

fn report(control: &str, r: &TaskResult) {
    let url = format!("{}/tasks/{}/done", control.trim_end_matches('/'), r.task_id);
    for attempt in 1..=3 {
        match ureq::post(&url).timeout(Duration::from_secs(10)).send_json(r) {
            Ok(_) => return,
            Err(e) => {
                log(format!("  report attempt {attempt} to {url} failed: {e}"));
                std::thread::sleep(Duration::from_secs(attempt));
            }
        }
    }
    log(format!("  GAVE UP reporting result for {}", r.task_id));
}

fn write_heartbeat(con: &mut redis::Connection, key: &str, hb: &Heartbeat) -> redis::RedisResult<()> {
    let body = serde_json::to_string(hb).unwrap();
    redis::cmd("SET").arg(key).arg(body).arg("EX").arg(15).query::<()>(con)
}

fn hostname() -> String {
    std::fs::read_to_string("/etc/hostname").map(|s| s.trim().to_string()).unwrap_or_else(|_| "worker".into())
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let mut pool = None;
    let mut id = std::env::var("WORKER_ID").ok();
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--pool" => { pool = args.get(i + 1).cloned(); i += 1; }
            "--id" => { id = args.get(i + 1).cloned(); i += 1; }
            a => bail!("unexpected argument {a}; usage: vc-worker --pool <name> [--id <worker_id>]"),
        }
        i += 1;
    }
    let pool = pool.ok_or_else(|| anyhow!("usage: vc-worker --pool <name> [--id <worker_id>]"))?;
    let id = id.unwrap_or_else(|| format!("{}-{}-{}", pool, hostname(), std::process::id()));
    let control = std::env::var("CONTROL_URL").context("CONTROL_URL must be set")?;
    let redis_url = std::env::var("REDIS_URL").unwrap_or_else(|_| "redis://127.0.0.1:6379/".into());

    let shutdown = Arc::new(AtomicBool::new(false));
    signal_hook::flag::register(signal_hook::consts::SIGTERM, shutdown.clone())?;
    signal_hook::flag::register(signal_hook::consts::SIGINT, shutdown.clone())?;

    let worker = Worker {
        id: id.clone(),
        pool: pool.clone(),
        blobs: blob::from_env()?,
        programs_json: programs::default_path(),
        prover: zk::prover()?,
    };
    let client = redis::Client::open(redis_url.as_str())?;
    let mut con = client.get_connection().context("connect to redis")?;

    let queue = format!("q:{pool}");
    let processing = format!("processing:{id}");
    // A previous run with this id may have been killed mid-task: give its tasks back to the queue.
    // Done before the first heartbeat, so a worker whose Redis user may not touch these keys (per-pool ACL
    // users, integration issue 17) stops here without ever announcing itself.
    loop {
        let back: Option<String> = redis::cmd("LMOVE").arg(&processing).arg(&queue).arg("RIGHT").arg("LEFT").query(&mut con)
            .with_context(|| format!("LMOVE {processing} -> {queue} (may this REDIS_URL user use {queue}, {processing} and worker:{id}? check --pool and the --id prefix)"))?;
        match back {
            Some(m) => log(format!("requeued a task left in {processing} by an earlier run: {}", m.chars().take(120).collect::<String>())),
            None => break,
        }
    }

    // Heartbeat thread with its own connection.
    let hb = Arc::new(Mutex::new(Heartbeat { worker_id: id.clone(), pool: pool.clone(), state: "idle", task_id: None }));
    let hb_thread = {
        let hb = hb.clone();
        let stop = shutdown.clone();
        let mut hcon = client.get_connection()?;
        let key = format!("worker:{id}");
        std::thread::spawn(move || {
            let mut last = std::time::Instant::now() - Duration::from_secs(10);
            while !stop.load(Ordering::Relaxed) {
                if last.elapsed() >= Duration::from_secs(5) {
                    let snapshot = hb.lock().unwrap().clone();
                    if let Err(e) = write_heartbeat(&mut hcon, &key, &snapshot) {
                        eprintln!("heartbeat failed: {e}");
                    }
                    last = std::time::Instant::now();
                }
                std::thread::sleep(Duration::from_millis(200));
            }
            let _ = redis::cmd("DEL").arg(&key).query::<()>(&mut hcon);
        })
    };

    let hb_key = format!("worker:{id}");
    log(format!("vc-worker {id} listening on {queue} (dev_mode={}, blobs={}, control={control})", zk::dev_mode(), worker.blobs.describe()));
    while !shutdown.load(Ordering::Relaxed) {
        let popped: Option<String> = match redis::cmd("BLMOVE").arg(&queue).arg(&processing).arg("LEFT").arg("RIGHT").arg(2).query(&mut con) {
            Ok(v) => v,
            Err(e) => {
                log(format!("redis BLMOVE error: {e}; retrying"));
                std::thread::sleep(Duration::from_secs(2));
                if let Ok(c) = client.get_connection() { con = c; }
                continue;
            }
        };
        let Some(msg) = popped else { continue };
        let done_with_msg = |con: &mut redis::Connection| {
            if let Err(e) = redis::cmd("LREM").arg(&processing).arg(1).arg(&msg).query::<()>(con) {
                log(format!("  could not remove the task from {processing}: {e}"));
            }
        };
        let task: Task = match serde_json::from_str(&msg) {
            Ok(t) => t,
            Err(e) => {
                log(format!("bad task message ({e}): {msg}"));
                if let Some(tid) = serde_json::from_str::<serde_json::Value>(&msg).ok().and_then(|v| v["task_id"].as_str().map(String::from)) {
                    let now = now_secs();
                    report(&control, &TaskResult { task_id: tid, status: "error", worker_id: id.clone(), pool: pool.clone(),
                        started_at: now, ended_at: now, output_key: None, segments: None, cycles: None, error: Some(format!("bad task message: {e}")), dev_mode: zk::dev_mode(), skipped_existing: None });
                }
                done_with_msg(&mut con);
                continue;
            }
        };
        {
            let mut h = hb.lock().unwrap();
            h.state = "busy";
            h.task_id = Some(task.task_id.clone());
            // Tell the control plane now, not at the next 5 s tick.
            if let Err(e) = write_heartbeat(&mut con, &hb_key, &h) {
                log(format!("  busy heartbeat failed: {e}"));
            }
        }
        log(format!("task {} ({} job {} program {})", task.task_id, task.kind, task.job_id, task.program));
        let started_at = now_secs();
        let res = worker.run(&task);
        let ended_at = now_secs();
        let result = match res {
            Ok(o) => {
                log(format!("  ok in {:.2}s -> {}{}", ended_at - started_at, o.output_key.as_deref().unwrap_or("-"), if o.skipped_existing { " (existing, skipped)" } else { "" }));
                TaskResult { task_id: task.task_id.clone(), status: "ok", worker_id: worker.id.clone(), pool: worker.pool.clone(),
                    started_at, ended_at, output_key: o.output_key, segments: o.segments, cycles: o.cycles, error: None, dev_mode: zk::dev_mode(),
                    skipped_existing: o.skipped_existing.then_some(true) }
            }
            Err(e) => {
                log(format!("  FAILED: {e:#}"));
                TaskResult { task_id: task.task_id.clone(), status: "error", worker_id: worker.id.clone(), pool: worker.pool.clone(),
                    started_at, ended_at, output_key: None, segments: None, cycles: None, error: Some(format!("{e:#}")), dev_mode: zk::dev_mode(), skipped_existing: None }
            }
        };
        report(&control, &result);
        done_with_msg(&mut con);
        let mut h = hb.lock().unwrap();
        h.state = "idle";
        h.task_id = None;
        let _ = write_heartbeat(&mut con, &hb_key, &h);
    }
    log("shutdown requested: no task running, stopping heartbeat");
    shutdown.store(true, Ordering::Relaxed);
    hb_thread.join().ok();
    log("vc-worker stopped cleanly");
    Ok(())
}
