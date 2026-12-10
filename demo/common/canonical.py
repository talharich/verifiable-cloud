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
