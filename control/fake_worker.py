"""Usage: python -m control.fake_worker --pool public [--id pub-1] [--speed 0.1] [--segments 4]"""
import argparse, base64, hashlib, json, os, signal, threading, time, random
import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from control.config import CFG
from control import infra

ap = argparse.ArgumentParser()
ap.add_argument("--pool", required=True, choices=["private", "confidential", "public"])
ap.add_argument("--id")
ap.add_argument("--speed", type=float, default=0.1)    # 0.1 = 10x faster than expected_seconds
ap.add_argument("--segments", type=int)                # fix the segment count for tests
args = ap.parse_args()
WID = args.id or f"{args.pool[:4]}-{os.getpid()}"
state = {"state": "idle", "task_id": None}
stop = threading.Event()

def beat():                                            # contract 4
    infra.r.set(f"worker:{WID}", json.dumps({"worker_id": WID, "pool": args.pool, **state}), ex=15)

def heartbeat_loop():
    while not stop.is_set():
        beat(); time.sleep(5)

def dec(k, blob):
    return AESGCM(base64.b64decode(k)).decrypt(blob[:12], blob[12:], None) if k else blob

def enc(k, data):
    if not k: return data
    nonce = os.urandom(12)
    return nonce + AESGCM(base64.b64decode(k)).encrypt(nonce, data, None)

def run(msg):
    k, kind, out = msg.get("enc_key_b64"), msg["kind"], {}
    time.sleep(CFG["expected_seconds"][kind] * args.speed * random.uniform(0.7, 1.3))
    if kind == "execute":
        data = dec(k, infra.get(msg["input_key"]))
        n = args.segments or (len(data) % 8) + 1
        for i in range(n):
            infra.put(f"{msg['pool']}/jobs/{msg['job_id']}/seg/{i}.bin", enc(k, data + bytes([i])))   # addition 12
        infra.put(msg["output_key"], b"journal:" + hashlib.sha256(data).digest())
        out = {"segments": n, "cycles": n * 2 ** 19}
    elif kind == "prove":
        seg = dec(k, infra.get(msg["segment_key"]))
        infra.put(msg["output_key"], hashlib.sha256(b"rcpt" + seg).digest())
    elif kind == "join":
        both = infra.get(msg["left_key"]) + infra.get(msg["right_key"])
        infra.put(msg["output_key"], hashlib.sha256(both).digest())
    elif kind == "finalize":
        journal = infra.get(f"{msg['pool']}/jobs/{msg['job_id']}/journal.bin")      # same as vc-worker
        infra.put(msg["output_key"], b"RECEIPT" + infra.get(msg["input_key"]) + journal)
    return out

def main():
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())   # finish the current task, then exit
    print(f"{WID} waiting on q:{args.pool}")
    while not stop.is_set():
        item = infra.r.blpop(f"q:{args.pool}", timeout=1)
        if not item: continue
        msg = json.loads(item[1])
        state.update(state="busy", task_id=msg["task_id"]); beat()
        t0, out, err = time.time(), {}, None
        try: out = run(msg)
        except Exception as e: err = repr(e)
        report(msg, {
            "task_id": msg["task_id"], "status": "error" if err else "ok", "worker_id": WID,
            "pool": args.pool, "started_at": t0, "ended_at": time.time(),
            "output_key": msg.get("output_key"), "segments": out.get("segments"),
            "cycles": out.get("cycles"), "error": err,
            "dev_mode": True})                         # fake proofs, so never mistaken for real ones
        state.update(state="idle", task_id=None); beat()

def report(msg, body, tries=6):
    """Like vc-worker's report(): retry while the control plane is unreachable (e.g. restarting), then
    give up without dying. A lost result is not lost work: the lease watchdog requeues a running task
    whose worker no longer names it. A duplicate result is ignored by the control plane."""
    for attempt in range(1, tries + 1):
        try:
            httpx.post(f"{CFG['api_url']}/tasks/{msg['task_id']}/done", timeout=10, json=body).raise_for_status()
            return
        except httpx.HTTPError as e:
            print(f"{WID}: report {msg['task_id']} attempt {attempt} failed: {e!r}")
            time.sleep(min(attempt, 5))

if __name__ == "__main__":
    main()
