use risc0_zkvm::guest::env;
use sha2::{Digest, Sha256};

fn main() {
    // read the input: number of hash iterations
    let loops: u32 = env::read();

    // repeatedly hash, starting from 32 zero bytes
    let mut h = [0u8; 32];
    for _ in 0..loops {
        h = Sha256::digest(&h).into();
    }

    // write public output to the journal
    env::commit(&(loops, h));
}
