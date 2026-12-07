//! programs.json: `[{"name": "...", "elf": "hashloop/target/.../hash_loop.bin", "image_id": "<64 hex chars>"}]`
//! Written by worker/scripts/make_programs_json.sh. Path from env PROGRAMS_JSON,
//! default `<repo>/guests/programs.json`. A relative `elf` path is relative to programs.json's folder.

use anyhow::{anyhow, Context, Result};
use risc0_zkvm::sha::Digest;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProgramEntry {
    pub name: String,
    pub elf: String,
    pub image_id: String,
}

pub struct Program {
    pub name: String,
    pub elf: Vec<u8>,
    pub image_id: Digest,
}

pub fn default_path() -> PathBuf {
    std::env::var("PROGRAMS_JSON").map(PathBuf::from).unwrap_or_else(|_| {
        Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("guests").join("programs.json")
    })
}

pub fn parse_image_id(hex_id: &str) -> Result<Digest> {
    let bytes = hex::decode(hex_id.trim()).context("image_id is not hex")?;
    Digest::try_from(bytes.as_slice()).map_err(|_| anyhow!("image_id must be 32 bytes"))
}

pub fn image_id_hex(id: &Digest) -> String {
    hex::encode(id.as_bytes())
}

pub fn load_entries(path: &Path) -> Result<Vec<ProgramEntry>> {
    let text = std::fs::read_to_string(path)
        .with_context(|| format!("read {} (run worker/scripts/make_programs_json.sh)", path.display()))?;
    serde_json::from_str(&text).with_context(|| format!("parse {}", path.display()))
}

/// Look up `name` in programs.json and load its ELF.
pub fn load(path: &Path, name: &str) -> Result<Program> {
    let e = load_entries(path)?
        .into_iter()
        .find(|e| e.name == name)
        .ok_or_else(|| anyhow!("program {name:?} not in {}", path.display()))?;
    let elf_path = path.parent().unwrap_or(Path::new(".")).join(&e.elf);
    let elf = std::fs::read(&elf_path).with_context(|| format!("read ELF {}", elf_path.display()))?;
    let image_id = parse_image_id(&e.image_id)?;
    // Guard against a stale programs.json: the ELF on disk must still hash to the listed ID.
    let actual = risc0_zkvm::compute_image_id(&elf)?;
    if actual != image_id {
        return Err(anyhow!(
            "programs.json is stale for {name}: listed image_id {} but ELF hashes to {}",
            e.image_id,
            image_id_hex(&actual)
        ));
    }
    Ok(Program { name: e.name, elf, image_id })
}
