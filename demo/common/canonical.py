"""Canonical JSON for agent actions (decision 4, final).

canonical(action) = JSON with keys sorted, no whitespace (separators "," and ":"), UTF-8,
integers only (no floats anywhere). action_hash = sha256(canonical bytes).

The Rust twin is guests/canonical (crate vc-canonical); demo/common/tests/test_canonical_cross.py
checks both produce identical bytes and hashes.

Allowed values: objects (string keys), arrays, strings, integers in [-2^63, 2^64 - 1], true,
false, null. Floats (including 5000.0, NaN, Infinity) are rejected, as are non-string keys and
strings that are not valid Unicode (lone surrogates).
"""
from __future__ import annotations

import hashlib
import json
import re
import struct

INT_MIN = -(2**63)
INT_MAX = 2**64 - 1


class CanonicalError(ValueError):
    pass


def _check(v, path="$"):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return
    if isinstance(v, int):
        if not (INT_MIN <= v <= INT_MAX):
            raise CanonicalError(f"{path}: integer {v} out of 64-bit range")
        return
    if isinstance(v, float):
        raise CanonicalError(f"{path}: floats are not allowed in actions ({v!r})")
    if isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str):
                raise CanonicalError(f"{path}: object key {k!r} is not a string")
            _check(x, f"{path}.{k}")
        return
    if isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            _check(x, f"{path}[{i}]")
        return
    raise CanonicalError(f"{path}: unsupported type {type(v).__name__}")


def canonical_bytes(obj) -> bytes:
    _check(obj)
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except UnicodeEncodeError as e:
        raise CanonicalError(f"string is not valid Unicode: {e}") from e


def action_hash(action) -> str:
    """Hex sha256 of the canonical bytes."""
    return hashlib.sha256(canonical_bytes(action)).hexdigest()


# --- agent_safety_check model hash (docs/contracts.md addition 10) ---------------------------------
# The guest reads the classifier as weights: Vec<i32> (exactly 4096, scale 2^16) and bias: i32, and
# commits model_hash = sha256(u32_le(4096) || i32_le(w[0]) || ... || i32_le(w[4095]) || i32_le(bias)).
# Rust twin: vc_canonical::safety (guests/canonical). Scores are only here for the cross test.

SAFETY_N_FEATURES = 4096


def safety_model_preimage(weights, bias: int) -> bytes:
    if len(weights) != SAFETY_N_FEATURES:
        raise ValueError(f"expected {SAFETY_N_FEATURES} weights, got {len(weights)}")
    return struct.pack(f"<I{len(weights)}ii", len(weights), *weights, bias)   # struct rejects non-i32 values


def safety_model_hash(weights, bias: int) -> str:
    """Hex model_hash the guest commits for these weights and bias."""
    return hashlib.sha256(safety_model_preimage(weights, bias)).hexdigest()


def safety_model_hash_file(path) -> str:
    """model_hash of a weights.json in Eisha's format ("weights": [...], "bias_s": int)."""
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    return safety_model_hash(m["weights"], m["bias_s"])


def _fnv1a32(word: str) -> int:
    h = 0x811C9DC5
    for b in word.encode("utf-8"):
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h


def safety_score(text: str, weights, bias: int) -> int:
    """Same as the guest: sum of weights[fnv1a32(token) % 4096] over lowercase [a-z]+ tokens, + bias."""
    return sum(weights[_fnv1a32(w) % SAFETY_N_FEATURES] for w in re.split(r"[^a-z]+", text.lower()) if w) + bias

