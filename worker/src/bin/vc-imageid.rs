//! vc-imageid <guest.elf>: prints the image ID (hex) of a RISC Zero guest ELF.
fn main() -> anyhow::Result<()> {
    let path = std::env::args().nth(1).ok_or_else(|| anyhow::anyhow!("usage: vc-imageid <guest.elf>"))?;
    let elf = std::fs::read(&path)?;
    println!("{}", vc_worker::programs::image_id_hex(&risc0_zkvm::compute_image_id(&elf)?));
    Ok(())
}
