//! Canonical JSON for agent actions (decision 4, final), Rust twin of demo/common/canonical.py.
//!
//! canonical(action) = JSON with keys sorted, no whitespace, UTF-8, integers only.
//! action_hash = sha256(canonical bytes).
//!
//! The output is written by hand (not serde_json::to_string) so it matches Python's
//! `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` byte for byte:
//! strings escape only `"` `\` and control characters below 0x20 (`\b \f \n \r \t`, others as
//! `\u00xx` lowercase); everything else, including non-ASCII, is written as raw UTF-8.
//! Keys sort by Unicode code point (= UTF-8 byte order), like Python's `sorted()` on str.

use serde_json::Value;
use sha2::{Digest, Sha256};

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    /// A float (or an integer outside [-2^63, 2^64-1], which serde_json reads as a float).
    NotAnInteger(String),
    Parse(String),
}

impl core::fmt::Display for Error {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        match self {
            Error::NotAnInteger(n) => write!(f, "only integers are allowed, got {n}"),
            Error::Parse(e) => write!(f, "invalid JSON: {e}"),
        }
    }
}

fn write_str(s: &str, out: &mut Vec<u8>) {
    out.push(b'"');
    for c in s.chars() {
        match c {
            '"' => out.extend_from_slice(b"\\\""),
            '\\' => out.extend_from_slice(b"\\\\"),
            '\n' => out.extend_from_slice(b"\\n"),
            '\r' => out.extend_from_slice(b"\\r"),
            '\t' => out.extend_from_slice(b"\\t"),
            '\u{08}' => out.extend_from_slice(b"\\b"),
            '\u{0c}' => out.extend_from_slice(b"\\f"),
            c if (c as u32) < 0x20 => out.extend_from_slice(format!("\\u{:04x}", c as u32).as_bytes()),
            c => {
                let mut buf = [0u8; 4];
                out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
            }
        }
    }
    out.push(b'"');
}

fn write_value(v: &Value, out: &mut Vec<u8>) -> Result<(), Error> {
    match v {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(true) => out.extend_from_slice(b"true"),
        Value::Bool(false) => out.extend_from_slice(b"false"),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                out.extend_from_slice(i.to_string().as_bytes());
            } else if let Some(u) = n.as_u64() {
                out.extend_from_slice(u.to_string().as_bytes());
            } else {
                return Err(Error::NotAnInteger(n.to_string()));
            }
        }
        Value::String(s) => write_str(s, out),
        Value::Array(a) => {
            out.push(b'[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                write_value(x, out)?;
            }
            out.push(b']');
        }
        Value::Object(m) => {
            let mut keys: Vec<&String> = m.keys().collect();
            keys.sort();
            out.push(b'{');
            for (i, k) in keys.into_iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                write_str(k, out);
                out.push(b':');
                write_value(&m[k], out)?;
            }
            out.push(b'}');
        }
    }
    Ok(())
}

/// Canonical bytes of an already-parsed JSON value.
pub fn canonical_bytes(v: &Value) -> Result<Vec<u8>, Error> {
    let mut out = Vec::new();
    write_value(v, &mut out)?;
    Ok(out)
}

/// Parse JSON text, then canonicalize it.
pub fn canonical_bytes_from_str(json: &str) -> Result<Vec<u8>, Error> {
    let v: Value = serde_json::from_str(json).map_err(|e| Error::Parse(e.to_string()))?;
    canonical_bytes(&v)
}

/// sha256 of the canonical bytes.
pub fn action_hash(v: &Value) -> Result<[u8; 32], Error> {
    Ok(Sha256::digest(canonical_bytes(v)?).into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contract_example() {
        let a = r#"{"type":"transfer","from":"ACC-1001","to":"ACC-2042","amount_pkr":5000,"memo":"rent","nonce":"a91f3c","ts":1765020000}"#;
        assert_eq!(
            String::from_utf8(canonical_bytes_from_str(a).unwrap()).unwrap(),
            r#"{"amount_pkr":5000,"from":"ACC-1001","memo":"rent","nonce":"a91f3c","to":"ACC-2042","ts":1765020000,"type":"transfer"}"#
        );
    }

    #[test]
    fn floats_rejected() {
        for bad in [r#"{"x":1.0}"#, r#"{"x":1e3}"#, r#"{"x":18446744073709551616}"#, r#"[0.5]"#] {
            assert!(matches!(canonical_bytes_from_str(bad), Err(Error::NotAnInteger(_))), "{bad}");
        }
    }

    #[test]
    fn escapes() {
        let v = serde_json::json!({"s": "a\"b\\c\nd\u{1}é"});
        assert_eq!(canonical_bytes(&v).unwrap(), "{\"s\":\"a\\\"b\\\\c\\nd\\u0001é\"}".as_bytes());
    }
}
