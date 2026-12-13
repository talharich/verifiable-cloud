//! Split -> prove -> lift -> join -> finalize, using only public risc0-zkvm 3.1.0 APIs
//! (feature "prove"): `ExecutorImpl::run_with_callback`, `ProverServer::{prove_segment, lift, join}`,
//! `Receipt::new` + `Receipt::verify`.
//!
//! This mirrors what the library itself does in `ProverImpl::prove_session` followed by
//! `composite_to_succinct` (lift each segment, join them), except that each step is a separate
//! call so it can run on a different machine, and joins form a binary tree instead of a left fold.
//!
//! Dev mode (RISC0_DEV_MODE=1): every call still runs, but risc0's DevModeProver returns fake
//! receipts with zeroed claims, so the only receipt that can verify at the end is a `FakeReceipt`
//! (exactly what risc0 itself returns in dev mode). Dev mode checks plumbing, not cryptography.

use anyhow::{anyhow, bail, ensure, Context, Result};
use risc0_zkvm::{
    get_prover_server,
    sha::{Digest, Digestible},
    Assumptions, ExecutorEnv, ExecutorImpl, ExitCode, FakeReceipt, InnerReceipt, Journal, MaybePruned,
    NullSegmentRef, Output, ProverOpts, ProverServer, Receipt, ReceiptClaim, Segment, SegmentReceipt,
    SegmentRef, SuccinctReceipt, SystemState, VerifierContext,
};
use std::rc::Rc;

pub type Succinct = SuccinctReceipt<ReceiptClaim>;

/// Result of executing a guest and cutting it into segments.
pub struct ExecSummary {
    pub segments: usize,
    pub total_cycles: u64,
    pub user_cycles: u64,
    pub journal: Vec<u8>,
}

/// Is dev mode on (from RISC0_DEV_MODE, the same rule risc0 uses)?
pub fn dev_mode() -> bool {
    ProverOpts::default().dev_mode()
}

/// The local prover (in-process CPU prover, or DevModeProver in dev mode).
pub fn prover() -> Result<Rc<dyn ProverServer>> {
    get_prover_server(&ProverOpts::default())
}

/// Run the guest once and hand each segment to `on_segment` as it is cut.
/// `input` is passed to the guest as raw bytes (`ExecutorEnvBuilder::write_slice`).
pub fn execute<F>(elf: &[u8], input: &[u8], po2: u32, mut on_segment: F) -> Result<ExecSummary>
where
    F: FnMut(Segment) -> Result<()> + Send,
{
    let env = ExecutorEnv::builder()
        .write_slice(input)
        .segment_limit_po2(po2)
        .build()?;
    let mut exec = ExecutorImpl::from_elf(env, elf)?;
    let session = exec.run_with_callback(|seg| {
        on_segment(seg)?;
        Ok(Box::new(NullSegmentRef) as Box<dyn SegmentRef>)
    })?;
    ensure!(
        matches!(session.exit_code, ExitCode::Halted(0)),
        "guest did not halt cleanly: {:?}",
        session.exit_code
    );
    let stats = session.stats();
    Ok(ExecSummary {
        segments: stats.segments,
        total_cycles: stats.total_cycles,
        user_cycles: stats.user_cycles,
        journal: session.journal.map(|j| j.bytes).unwrap_or_default(),
    })
}

/// Prove one segment.
pub fn prove_segment(prover: &dyn ProverServer, seg: &Segment) -> Result<SegmentReceipt> {
    prover.prove_segment(&VerifierContext::default(), seg)
}

/// The last segment of a session is the one whose claim ends in Halted.
pub fn is_final_segment(r: &SegmentReceipt) -> bool {
    matches!(r.claim.exit_code, ExitCode::Halted(_))
}

/// Fill the journal into the final segment's claim before lifting, as risc0's own
/// `prove_session` does. The new value must hash to the same digest the seal already commits
/// to, so this only un-prunes a field; it cannot change what is proven.
pub fn attach_journal(r: &mut SegmentReceipt, journal: &[u8]) -> Result<()> {
    if dev_mode() {
        return Ok(()); // fake receipts carry zeroed claims; nothing to attach to.
    }
    let out: MaybePruned<Option<Output>> = MaybePruned::Value(Some(Output {
        journal: MaybePruned::Pruned(Journal::new(journal.to_vec()).digest()),
        assumptions: Assumptions(vec![]).into(),
    }));
    let have = r.claim.output.digest();
    ensure!(
        out.digest() == have,
        "journal does not match the final segment's proven output (want {}, got {})",
        have,
        out.digest()
    );
    r.claim.output = out;
    Ok(())
}

pub fn lift(prover: &dyn ProverServer, r: &SegmentReceipt) -> Result<Succinct> {
    prover.lift(r)
}

pub fn join(prover: &dyn ProverServer, a: &Succinct, b: &Succinct) -> Result<Succinct> {
    prover.join(a, b)
}

/// Wrap the single joined receipt with the journal into a full Receipt and verify it against
/// the image ID. Returns the verified receipt.
pub fn finalize(root: Succinct, journal: Vec<u8>, image_id: Digest) -> Result<Receipt> {
    let receipt = if dev_mode() {
        // Same as risc0's dev-mode output: a FakeReceipt over the expected claim.
        let claim = ReceiptClaim::ok(image_id, journal.clone());
        Receipt::new(InnerReceipt::Fake(FakeReceipt::new(claim)), journal)
    } else {
        Receipt::new(InnerReceipt::Succinct(root), journal)
    };
    receipt
        .verify(image_id)
        .map_err(|e| anyhow!("final receipt failed verification: {e}"))?;
    Ok(receipt)
}

/// Join a list of consecutive receipts as a binary tree: (0+1), (2+3), ... then pairs of those.
/// An odd one out is carried up unchanged. `on_join(level, left_range, right_range, secs)`
/// is called after every join, for timing.
pub fn join_tree<F>(prover: &dyn ProverServer, leaves: Vec<Succinct>, mut on_join: F) -> Result<Succinct>
where
    F: FnMut(usize, (usize, usize), (usize, usize), f64),
{
    if leaves.is_empty() {
        bail!("nothing to join");
    }
    let mut level: Vec<(Succinct, (usize, usize))> =
        leaves.into_iter().enumerate().map(|(i, r)| (r, (i, i))).collect();
    let mut depth = 0;
    while level.len() > 1 {
        depth += 1;
        let mut next = Vec::with_capacity(level.len().div_ceil(2));
        let mut it = level.into_iter();
        while let Some((a, ra)) = it.next() {
            match it.next() {
                Some((b, rb)) => {
                    let t = std::time::Instant::now();
                    let j = join(prover, &a, &b).with_context(|| format!("join {ra:?}+{rb:?}"))?;
                    on_join(depth, ra, rb, t.elapsed().as_secs_f64());
                    next.push((j, (ra.0, rb.1)));
                }
                None => next.push((a, ra)),
            }
        }
        level = next;
    }
    Ok(level.pop().unwrap().0)
}

// ---- Integration issue 18: a task can run twice (BLMOVE + the watchdog's requeue). Before doing the work,
// prove / join / finalize check whether their output already exists and is valid; these say whether it is.

/// Dev mode: risc0's DevModeProver gives exactly this fake receipt for every prove+lift and every join
/// (empty seal, hashfn "fake", every digest zero), so in dev mode "valid" means exactly that shape.
fn fake_shape(r: &Succinct) -> Result<()> {
    ensure!(
        r.hashfn == "fake" && r.seal.is_empty() && r.claim.digest() == Digest::ZERO
            && r.control_id == Digest::ZERO && r.verifier_parameters == Digest::ZERO,
        "not the dev-mode fake receipt"
    );
    Ok(())
}

/// Same field order as `risc0_zkvm::Segment` (bincode reads fields in order). Used only to read the
/// executor's claim for the segment (pre/post state roots), which risc0-zkvm keeps crate-private.
#[derive(serde::Deserialize)]
struct SegmentClaimView {
    _index: u32,
    inner: risc0_circuit_rv32im::execute::Segment,
    _output: Option<Output>,
}

/// Is `r` a valid lifted receipt for the segment whose (decrypted) blob is `segment`?
/// Real mode: the seal verifies (`verify_integrity`) and the claim is the one proving this segment
/// gives: same pre and post state roots (memory Merkle roots at the start and end of the segment), exit
/// code kind, input and output digests, built exactly as risc0's `decode_from_seal_v2` builds them.
pub fn check_segment_receipt(segment: &[u8], r: &Succinct) -> Result<()> {
    if dev_mode() {
        return fake_shape(r);
    }
    r.verify_integrity().map_err(|e| anyhow!("receipt does not verify: {e}"))?;
    let want = bincode::deserialize::<SegmentClaimView>(segment).context("segment blob")?.inner.claim;
    let c = r.claim.as_value().map_err(|_| anyhow!("receipt claim is pruned"))?;
    ensure!(
        matches!(c.exit_code, ExitCode::SystemSplit) == want.terminate_state.is_none(),
        "exit code {:?} does not fit this segment", c.exit_code
    );
    let post = if matches!(c.exit_code, ExitCode::Halted(_)) { Digest::ZERO } else { want.post_state };
    ensure!(c.pre.digest() == SystemState { pc: 0, merkle_root: want.pre_state }.digest(), "pre state differs (a receipt for another segment)");
    ensure!(c.post.digest() == SystemState { pc: 0, merkle_root: post }.digest(), "post state differs (a receipt for another segment)");
    ensure!(c.input.digest() == want.input, "input digest differs");
    ensure!(c.output.digest() == want.output.unwrap_or_default(), "output digest differs");
    Ok(())
}

/// Is `r` a valid join of `left` and `right`? Real mode: the seal verifies and the claim is exactly
/// `left.claim.join(right.claim)` (what risc0's join proves: left's pre state to right's post state).
pub fn check_join_receipt(left: &Succinct, right: &Succinct, r: &Succinct) -> Result<()> {
    if dev_mode() {
        return fake_shape(r);
    }
    r.verify_integrity().map_err(|e| anyhow!("receipt does not verify: {e}"))?;
    let want = left.claim.join(&right.claim).map_err(|e| anyhow!("left/right claims: {e}"))?;
    ensure!(r.claim.digest() == want.digest(), "claim is not the join of left and right");
    Ok(())
}

/// Is `r` this job's final receipt? Its journal is the job's journal and it verifies against the image ID
/// (a FakeReceipt verifies only with dev mode on, so a real worker never accepts a dev-mode receipt).
pub fn check_final_receipt(r: &Receipt, journal: &[u8], image_id: Digest) -> Result<()> {
    ensure!(r.journal.bytes == journal, "journal differs from the job's journal");
    r.verify(image_id).map_err(|e| anyhow!("receipt does not verify: {e}"))?;
    Ok(())
}
