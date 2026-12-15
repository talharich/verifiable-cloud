//! Task 2: prove that split -> prove -> lift -> join -> finalize works with risc0-zkvm 3.1.0.
//!
//! Usage: split_prove_merge <guest.elf> <loops> [po2=19]
//!
//! 1. execute the guest once, collecting its segments (chunks)
//! 2. prove each segment separately
//! 3. lift each segment receipt into a succinct receipt
//! 4. join them pairwise as a binary tree: (0+1), (2+3), then (01+23)
//! 5. wrap the root with the journal into a full Receipt and verify it against the image ID
//!
//! Every segment and receipt is round-tripped through bincode bytes, as it would be when sent
//! between machines. Each step's time and size goes to split_merge_steps.csv: bench/results/ for real
//! proofs, worker/results/dev/ in dev mode (fake receipts; integration issue 15).

use anyhow::{Context, Result};
use std::io::Write;
use std::path::PathBuf;
use std::time::Instant;
use vc_worker::{peak_ram_mb, programs::image_id_hex, zk};

struct Csv {
    f: std::fs::File,
    mode: &'static str,
    run: String,
    loops: u32,
    po2: u32,
}

impl Csv {
    fn open(mode: &'static str, loops: u32, po2: u32) -> Result<Self> {
        let dir = vc_worker::results_dir(mode == "dev");
        std::fs::create_dir_all(&dir)?;
        let path: PathBuf = dir.join("split_merge_steps.csv");
        eprintln!("rows ({mode}) -> {}", path.display());
        let new = !path.exists();
        let mut f = std::fs::OpenOptions::new().create(true).append(true).open(&path)?;
        if new {
            writeln!(f, "run,mode,loops,chunk_po2,step,item,seconds,bytes")?;
        }
        let run = format!("{}", vc_worker::now_secs() as u64);
        Ok(Self { f, mode, run, loops, po2 })
    }
    fn row(&mut self, step: &str, item: &str, secs: f64, bytes: usize) -> Result<()> {
        writeln!(self.f, "{},{},{},{},{},{},{:.3},{}", self.run, self.mode, self.loops, self.po2, step, item, secs, bytes)?;
        self.f.flush()?;
        Ok(())
    }
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 3 {
        eprintln!("usage: {} <guest.elf> <loops> [po2=19]", args[0]);
        std::process::exit(2);
    }
    let elf = std::fs::read(&args[1]).with_context(|| format!("read {}", args[1]))?;
    let loops: u32 = args[2].parse().context("loops must be a u32")?;
    let po2: u32 = args.get(3).map(|s| s.parse()).transpose()?.unwrap_or(19);
    let dev = zk::dev_mode();
    let mode = if dev { "dev" } else { "real" };
    let image_id = risc0_zkvm::compute_image_id(&elf)?;
    let mut csv = Csv::open(mode, loops, po2)?;
    let t_all = Instant::now();

    println!("== split_prove_merge: {} | loops={loops} po2={po2} | image {}", if dev { "DEV MODE (plumbing only, fake receipts)" } else { "REAL" }, image_id_hex(&image_id));

    // 1. execute -> segments (serialized, as they would be stored/sent)
    let t = Instant::now();
    let mut seg_bytes: Vec<Vec<u8>> = Vec::new();
    let summary = zk::execute(&elf, &loops.to_le_bytes(), po2, |seg| {
        seg_bytes.push(bincode::serialize(&seg)?);
        Ok(())
    })?;
    let exec_s = t.elapsed().as_secs_f64();
    let total_seg_bytes: usize = seg_bytes.iter().map(|b| b.len()).sum();
    csv.row("execute", "all", exec_s, total_seg_bytes)?;
    println!("[1] execute: {} chunks, total cycles {}, user cycles {}, {:.2}s", summary.segments, summary.total_cycles, summary.user_cycles, exec_s);

    // 2+3. prove each segment, then lift it
    let prover = zk::prover()?;
    let mut lifted_bytes: Vec<Vec<u8>> = Vec::new();
    for (i, b) in seg_bytes.iter().enumerate() {
        let seg: risc0_zkvm::Segment = bincode::deserialize(b).context("deserialize segment")?;
        csv.row("segment_size", &i.to_string(), 0.0, b.len())?;

        let t = Instant::now();
        let mut sr = zk::prove_segment(prover.as_ref(), &seg)?;
        let prove_s = t.elapsed().as_secs_f64();
        let sr_len = bincode::serialize(&sr)?.len();
        csv.row("prove_segment", &i.to_string(), prove_s, sr_len)?;

        if zk::is_final_segment(&sr) {
            zk::attach_journal(&mut sr, &summary.journal)?;
        }

        let t = Instant::now();
        let lifted = zk::lift(prover.as_ref(), &sr)?;
        let lift_s = t.elapsed().as_secs_f64();
        let lb = bincode::serialize(&lifted)?;
        csv.row("lift", &i.to_string(), lift_s, lb.len())?;
        println!("[2] segment {i}: prove {prove_s:.2}s ({sr_len} B) | [3] lift {lift_s:.2}s ({} B)", lb.len());
        lifted_bytes.push(lb);
    }

    // 4. binary-tree join (receipts come back from bytes, as from blob storage)
    let leaves: Vec<zk::Succinct> = lifted_bytes
        .iter()
        .map(|b| bincode::deserialize(b).context("deserialize lifted receipt"))
        .collect::<Result<_>>()?;
    let mut join_rows = Vec::new();
    let root = zk::join_tree(prover.as_ref(), leaves, |lvl, a, b, s| {
        println!("[4] join level {lvl}: {}-{} + {}-{} in {s:.2}s", a.0, a.1, b.0, b.1);
        join_rows.push((format!("L{lvl}:{}-{}+{}-{}", a.0, a.1, b.0, b.1), s));
    })?;
    for (item, s) in &join_rows {
        csv.row("join", item, *s, 0)?;
    }
    let root_bytes = bincode::serialize(&root)?;
    let root: zk::Succinct = bincode::deserialize(&root_bytes)?;

    // 5. wrap with journal, verify against image ID
    let t = Instant::now();
    let receipt = zk::finalize(root, summary.journal.clone(), image_id)?;
    let fin_s = t.elapsed().as_secs_f64();
    let receipt_bytes = bincode::serialize(&receipt)?;
    let receipt_len = receipt_bytes.len();
    csv.row("finalize_verify", "root", fin_s, receipt_len)?;
    if let Ok(p) = std::env::var("SAVE_RECEIPT") {
        std::fs::write(&p, &receipt_bytes).with_context(|| format!("write {p}"))?;
        println!("    saved final receipt to {p}");
    }

    let (j_loops, h): (u32, [u8; 32]) = receipt.journal.decode()?;
    anyhow::ensure!(j_loops == loops, "journal loops {j_loops} != {loops}");
    let total_s = t_all.elapsed().as_secs_f64();
    let ram = peak_ram_mb();
    csv.row("total", "all", total_s, receipt_len)?;
    csv.row("peak_ram_mb", "all", 0.0, ram as usize)?;

    println!("[5] finalize + verify against image ID: OK in {fin_s:.3}s");
    println!("== RESULT: VERIFIED ({}) | chunks {} | final receipt {:.1} KB | total {:.1}s | peak RAM {:.0} MB | hash starts {}",
        if dev { "dev-mode fake receipt: plumbing only" } else { "real succinct receipt" },
        summary.segments, receipt_len as f64 / 1024.0, total_s, ram, &hex::encode(h)[..16]);
    Ok(())
}
