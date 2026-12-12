"""Builds the guest input files that E3 and `vc submit` send (raw guest input, as vc-worker expects).

    python bench/make_inputs.py [--loops 100]

  bench/inputs/hash_loop.bin           u32 loop count, little-endian (100 loops = 1 segment at po2 19)
  bench/inputs/agent_safety_check.bin  honest rent transfer + guests/agent_safety/policy.json + the
                                       classifier weights file as model bytes
  bench/inputs/safety_action.json      the action itself (DemoBank needs it next to the receipt)

The safety input is what `host write-input` in guests/agent_safety writes: risc0 serde words,
little-endian, for (String action_json, String policy_json, Vec<u8> model). In risc0 serde a String
is its byte length as one word followed by the bytes packed 4 per word (zero-padded), and a Vec<u8>
is its length as one word followed by one word per byte.
"""
import argparse, json, os, struct

def words_str(s: bytes):
    pad = s + b"\0" * (-len(s) % 4)
    return [len(s)] + list(struct.unpack(f"<{len(pad) // 4}I", pad))

def words_bytes(b: bytes):
    return [len(b)] + list(b)

def pack(words):
    return struct.pack(f"<{len(words)}I", *words)

def safety_input(action_json: str, policy_json: str, model: bytes) -> bytes:
    return pack(words_str(action_json.encode()) + words_str(policy_json.encode()) + words_bytes(model))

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
    data = safety_input(action_json, open("guests/agent_safety/policy.json").read(),
                        open("guests/agent_safety/weights.json", "rb").read())
    open("bench/inputs/agent_safety_check.bin", "wb").write(data)

    for f in sorted(os.listdir("bench/inputs")):
        print(f"{os.path.getsize(f'bench/inputs/{f}'):>8}  bench/inputs/{f}")
