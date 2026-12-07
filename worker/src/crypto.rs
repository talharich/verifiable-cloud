//! AES-256-GCM for segments in non-public pools, keyed by the per-job key
//! (`enc_key_b64` in contract 2). Blob layout: 12-byte random nonce || ciphertext+tag.

use aes_gcm::aead::{Aead, AeadCore, KeyInit, OsRng};
use aes_gcm::{Aes256Gcm, Key, Nonce};
use anyhow::{anyhow, bail, Result};
use base64::Engine;

const NONCE_LEN: usize = 12;

pub fn key_from_b64(b64: &str) -> Result<[u8; 32]> {
    let raw = base64::engine::general_purpose::STANDARD
        .decode(b64.trim())
        .map_err(|e| anyhow!("enc_key_b64 is not valid base64: {e}"))?;
    raw.as_slice()
        .try_into()
        .map_err(|_| anyhow!("enc_key_b64 must decode to 32 bytes, got {}", raw.len()))
}

pub fn encrypt(key: &[u8; 32], plain: &[u8]) -> Result<Vec<u8>> {
    let cipher = Aes256Gcm::new(Key::<Aes256Gcm>::from_slice(key));
    let nonce = Aes256Gcm::generate_nonce(&mut OsRng);
    let ct = cipher
        .encrypt(&nonce, plain)
        .map_err(|_| anyhow!("AES-GCM encryption failed"))?;
    let mut out = Vec::with_capacity(NONCE_LEN + ct.len());
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&ct);
    Ok(out)
}

pub fn decrypt(key: &[u8; 32], blob: &[u8]) -> Result<Vec<u8>> {
    if blob.len() < NONCE_LEN + 16 {
        bail!("encrypted blob too short ({} bytes)", blob.len());
    }
    let cipher = Aes256Gcm::new(Key::<Aes256Gcm>::from_slice(key));
    let (nonce, ct) = blob.split_at(NONCE_LEN);
    cipher
        .decrypt(Nonce::from_slice(nonce), ct)
        .map_err(|_| anyhow!("AES-GCM decryption failed (wrong key or tampered blob)"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_tamper() {
        let key = [7u8; 32];
        let ct = encrypt(&key, b"segment bytes").unwrap();
        assert_eq!(decrypt(&key, &ct).unwrap(), b"segment bytes");
        let mut bad = ct.clone();
        *bad.last_mut().unwrap() ^= 1;
        assert!(decrypt(&key, &bad).is_err());
        assert!(decrypt(&[8u8; 32], &ct).is_err());
    }

    #[test]
    fn key_parsing() {
        let b64 = base64::engine::general_purpose::STANDARD.encode([1u8; 32]);
        assert_eq!(key_from_b64(&b64).unwrap(), [1u8; 32]);
        let short = base64::engine::general_purpose::STANDARD.encode([1u8; 16]);
        assert!(key_from_b64(&short).is_err());
    }
}
