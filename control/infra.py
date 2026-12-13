import json, os, redis
from control.config import CFG

POOLS = ("private", "confidential", "public")
r = redis.Redis.from_url(CFG["redis_url"], decode_responses=True)

# Blob storage. "local" = a folder shared with vc-worker (its BLOB_DIR): key K is the file
# <blob_dir>/K, written via temp file + rename, the same layout as worker/src/blob.rs.
# "s3" = S3-compatible storage (the compose MinIO, or GCS), for when workers run on other machines.
BACKEND = CFG.get("blob_backend", "s3")

if BACKEND == "local":
    ROOT = os.path.abspath(CFG["blob_dir"])

    def _path(key):
        parts = key.split("/")
        if key.startswith("/") or "\\" in key or any(p in ("", ".", "..") for p in parts):
            raise ValueError(f"bad blob key {key!r}")
        return os.path.join(ROOT, *parts)

    def ensure_bucket(): os.makedirs(ROOT, exist_ok=True)

    def put(key, data: bytes):
        p = _path(key); os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.tmp-{os.getpid()}"
        with open(tmp, "wb") as f: f.write(data)
        os.replace(tmp, p)

    def get(key) -> bytes:
        with open(_path(key), "rb") as f: return f.read()

    def delete_prefix(prefix, keep=()):
        base = _path(prefix.rstrip("/"))
        for d, _, files in os.walk(base, topdown=False):
            for name in files:
                full = os.path.join(d, name)
                if os.path.relpath(full, ROOT).replace(os.sep, "/") not in keep:
                    os.remove(full)
            if not os.listdir(d):
                os.rmdir(d)
else:
    import boto3
    from botocore.exceptions import ClientError
    s3 = boto3.client("s3", endpoint_url=CFG["s3_endpoint"], region_name="us-east-1",
                      aws_access_key_id=CFG["s3_access_key"], aws_secret_access_key=CFG["s3_secret_key"])
    BUCKET = CFG["bucket"]

    def ensure_bucket():
        try: s3.head_bucket(Bucket=BUCKET)
        except ClientError: s3.create_bucket(Bucket=BUCKET)

    def put(key, data: bytes): s3.put_object(Bucket=BUCKET, Key=key, Body=data)
    def get(key) -> bytes: return s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()

    def delete_prefix(prefix, keep=()):
        for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", []):
            if o["Key"] not in keep:
                s3.delete_object(Bucket=BUCKET, Key=o["Key"])

def push(pool, msg: dict):
    r.rpush(f"q:{pool}", json.dumps(msg))

def queued_task_ids() -> set:
    """task_id of every message waiting in any pool's queue."""
    ids = set()
    for p in POOLS:
        for raw in r.lrange(f"q:{p}", 0, -1):
            try:
                ids.add(json.loads(raw)["task_id"])
            except (ValueError, KeyError):
                continue
    return ids

def remove_queued(pool, job_id) -> int:
    """Remove every task of job_id still waiting in q:<pool>; returns how many were removed.
    Items carry the job key, so they are matched by their parsed job_id, not by text."""
    removed = 0
    for raw in r.lrange(f"q:{pool}", 0, -1):
        try:
            if json.loads(raw).get("job_id") == job_id:
                removed += r.lrem(f"q:{pool}", 1, raw)
        except ValueError:
            continue
    return removed

def live_workers():                     # heartbeats expire after 15 s, so these are alive
    return [json.loads(v) for k in r.scan_iter("worker:*") if (v := r.get(k))]

def cluster_state():                    # input to place() in Step 9
    st = {p: {"queue": r.llen(f"q:{p}"), "workers": 0, "idle": 0} for p in POOLS}
    for w in live_workers():
        if w["pool"] in st:
            st[w["pool"]]["workers"] += 1
            st[w["pool"]]["idle"] += w["state"] == "idle"
    return st
