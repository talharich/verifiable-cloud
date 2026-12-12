import json, boto3, redis
from botocore.exceptions import ClientError
from control.config import CFG

POOLS = ("private", "confidential", "public")
r = redis.Redis.from_url(CFG["redis_url"], decode_responses=True)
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

def live_workers():                     # heartbeats expire after 15 s, so these are alive
    return [json.loads(v) for k in r.scan_iter("worker:*") if (v := r.get(k))]

def cluster_state():                    # input to place() in Step 9
    st = {p: {"queue": r.llen(f"q:{p}"), "workers": 0, "idle": 0} for p in POOLS}
    for w in live_workers():
        if w["pool"] in st:
            st[w["pool"]]["workers"] += 1
            st[w["pool"]]["idle"] += w["state"] == "idle"
    return st
