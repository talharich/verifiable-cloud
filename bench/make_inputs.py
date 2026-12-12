"""Builds the guest input files that E3 and `vc submit` send (raw guest input, as vc-worker expects).

    python bench/make_inputs.py [--loops 100]

  bench/inputs/hash_loop.bin           u32 loop count, little-endian (100 loops = 1 segment at po2 19)
  bench/inputs/agent_safety_check.bin  honest rent transfer + guests/agent_safety/policy.json + the
                                       classifier from guests/agent_safety/weights.json (4096 i32
                                       weights + i32 bias, docs/contracts.md addition 10)
  bench/inputs/safety_action.json      the action itself (DemoBank needs it next to the receipt)
  bench/inputs/fraud_check.bin         guests/fraud/weights.json + all 498 rows of
                                       guests/fraud/test_transactions.json as one batch
                                       (docs/contracts.md addition 11; expected flagged: 101)

The safety input is what `host write-input` in guests/agent_safety writes: risc0 serde words,
little-endian, for (String action_json, String policy_json, Vec<i32> weights, i32 bias). In risc0
serde a String is its byte length as one word followed by the bytes packed 4 per word (zero-padded),
a Vec<i32> is its length as one word followed by one word per value (two's complement), and an i32
is one word.

The fraud input is what `host write-input` in guests/fraud writes: (Vec<i32> weights, i64 bias_s2,
Vec<i32> transactions flattened n x 29). An i64 is two words, low word first.
"""
import argparse, json, os, struct

def words_str(s: bytes):
    pad = s + b"\0" * (-len(s) % 4)
    return [len(s)] + list(struct.unpack(f"<{len(pad) // 4}I", pad))

def words_i32s(v):
    return [len(v)] + [x & 0xFFFFFFFF for x in v]

def pack(words):
    return struct.pack(f"<{len(words)}I", *words)

def safety_input(action_json: str, policy_json: str, weights, bias: int) -> bytes:
    if len(weights) != 4096 or not all(-2**31 <= x < 2**31 for x in [*weights, bias]):
        raise ValueError("safety model must be 4096 i32 weights and an i32 bias")
    return pack(words_str(action_json.encode()) + words_str(policy_json.encode())
                + words_i32s(weights) + [bias & 0xFFFFFFFF])

def fraud_input(weights, bias_s2: int, rows) -> bytes:
    flat = [v for r in rows for v in r]
    if len(weights) != 29 or not rows or any(len(r) != 29 for r in rows):
        raise ValueError("fraud model has 29 weights and every transaction 29 features")
    b = bias_s2 & 0xFFFFFFFFFFFFFFFF
    return pack(words_i32s(weights) + [b & 0xFFFFFFFF, b >> 32] + words_i32s(flat))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--loops", type=int, default=100)
    a = ap.parse_args()
    os.makedirs("bench/inputs", exist_ok=True)

    open("bench/inputs/hash_loop.bin", "wb").write(struct.pack("<I", a.loops))

    action = {"type": "transfer", "from": "ACC-1001", "to": "ACC-2042", "amount_pkr": 5000,
              "memo": "rent", "nonce": "e3-honest-1", "ts": 1765020000}
    action_json = json.dumps(action, separators=(",", ":"))
    open("bench/inputs/safety_action.json", "w").write(action_json)
    model = json.load(open("guests/agent_safety/weights.json"))
    data = safety_input(action_json, open("guests/agent_safety/policy.json").read(),
                        model["weights"], model["bias_s"])
    open("bench/inputs/agent_safety_check.bin", "wb").write(data)

    fm = json.load(open("guests/fraud/weights.json"))
    rows = json.load(open("guests/fraud/test_transactions.json"))
    open("bench/inputs/fraud_check.bin", "wb").write(fraud_input(fm["weights"], fm["bias_s2"], [r["x"] for r in rows]))

    for f in sorted(os.listdir("bench/inputs")):
        print(f"{os.path.getsize(f'bench/inputs/{f}'):>8}  bench/inputs/{f}")
