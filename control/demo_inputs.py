"""Guest inputs for the demo console (control/ui). Same bytes as bench/make_inputs.py, which the
experiments use (tests/test_ui_api.py checks they match):

  hash_loop           u32 loop count, little-endian (100 loops = 1 segment at po2 19)
  agent_safety_check  risc0 serde words for (String action_json, String policy_json, Vec<i32> weights, i32 bias)
  fraud_check         risc0 serde words for (Vec<i32> weights, i64 bias_s2, Vec<i32> rows flattened n x 29)

The safety and fraud models live in guests/ (Part 1). The control-api container mounts only control/,
so there those two programs show as unavailable unless guests/ is mounted too (VC_GUESTS_DIR).
"""
import json, os, struct, time, uuid
from pathlib import Path

GUESTS = Path(os.environ.get("VC_GUESTS_DIR") or Path(__file__).resolve().parent.parent / "guests")

def _words_str(s: bytes):
    pad = s + b"\0" * (-len(s) % 4)
    return [len(s)] + list(struct.unpack(f"<{len(pad) // 4}I", pad))

def _words_i32s(v):
    return [len(v)] + [x & 0xFFFFFFFF for x in v]

def _pack(words):
    return struct.pack(f"<{len(words)}I", *words)

def hash_loop(loops: int) -> bytes:
    if not 1 <= loops <= 100_000:
        raise ValueError("loops must be 1..100000")
    return struct.pack("<I", loops)

def safety_action(to="ACC-2042", amount_pkr=5000, memo="rent"):
    """A DemoBank transfer as the agent would send it (fresh nonce, so DemoBank won't refuse a replay)."""
    return {"type": "transfer", "from": "ACC-1001", "to": str(to), "amount_pkr": int(amount_pkr),
            "memo": str(memo), "nonce": f"demo-{uuid.uuid4().hex[:10]}", "ts": int(time.time())}

def agent_safety_check(action: dict) -> bytes:
    model = json.loads((GUESTS / "agent_safety" / "weights.json").read_text())
    policy = (GUESTS / "agent_safety" / "policy.json").read_text()
    weights, bias = model["weights"], model["bias_s"]
    if len(weights) != 4096:
        raise ValueError("safety model must have 4096 weights")
    action_json = json.dumps(action, separators=(",", ":"))
    return _pack(_words_str(action_json.encode()) + _words_str(policy.encode())
                 + _words_i32s(weights) + [bias & 0xFFFFFFFF])

def fraud_check(n_rows=None) -> bytes:
    fm = json.loads((GUESTS / "fraud" / "weights.json").read_text())
    rows = [r["x"] for r in json.loads((GUESTS / "fraud" / "test_transactions.json").read_text())]
    rows = rows[:n_rows] if n_rows else rows
    if len(fm["weights"]) != 29 or not rows or any(len(r) != 29 for r in rows):
        raise ValueError("fraud model has 29 weights and every transaction 29 features")
    b = fm["bias_s2"] & 0xFFFFFFFFFFFFFFFF
    return _pack(_words_i32s(fm["weights"]) + [b & 0xFFFFFFFF, b >> 32] + _words_i32s([v for r in rows for v in r]))

def available() -> dict:
    """Which programs the console can build inputs for here."""
    return {"hash_loop": True,
            "agent_safety_check": (GUESTS / "agent_safety" / "weights.json").is_file(),
            "fraud_check": (GUESTS / "fraud" / "weights.json").is_file()}
