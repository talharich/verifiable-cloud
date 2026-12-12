#!/usr/bin/env python3
"""MinIO check through the S3 API: PUT an object, GET it back, compare, DELETE it.

  .venv/bin/python infra/s3_check.py [--endpoint http://HOST:9000]   (default: http://127.0.0.1:9000)

Uses MINIO_ROOT_USER / MINIO_ROOT_PASSWORD / MINIO_BUCKET from infra/.env (never printed).
Standard library only: requests are signed with AWS Signature V4, like any S3 client.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vc_common import load_env  # noqa: E402

REGION = "us-east-1"  # MinIO's default region


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def s3(method: str, endpoint: str, bucket: str, key: str, access: str, secret: str, body: bytes = b"") -> tuple[int, bytes]:
    u = urlparse(endpoint)
    host = u.netloc
    path = "/" + quote(f"{bucket}/{key}")
    now = dt.datetime.now(dt.timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    payload = hashlib.sha256(body).hexdigest()
    headers = {"host": host, "x-amz-content-sha256": payload, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, path, "", *(f"{k}:{headers[k]}" for k in sorted(headers)), "", signed, payload])
    scope = f"{day}/{REGION}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret).encode(), day), REGION), "s3"), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(f"{u.scheme}://{host}{path}", data=body if method == "PUT" else None, method=method)
    for h, v in headers.items():
        if h != "host":
            req.add_header(h, v)
    req.add_header("Authorization", f"AWS4-HMAC-SHA256 Credential={access}/{scope}, SignedHeaders={signed}, Signature={sig}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:9000")
    a = ap.parse_args()
    cfg = load_env()
    access, secret = cfg.get("MINIO_ROOT_USER"), cfg.get("MINIO_ROOT_PASSWORD")
    bucket = cfg.get("MINIO_BUCKET") or "vc-blobs"
    if not access or not secret:
        sys.exit("set MINIO_ROOT_USER and MINIO_ROOT_PASSWORD in infra/.env")
    key = f"healthcheck/s3_check-{int(time.time())}.bin"
    body = os.urandom(4096)
    t0 = time.monotonic()
    try:
        put = s3("PUT", a.endpoint, bucket, key, access, secret, body)
    except (urllib.error.URLError, OSError) as e:
        print(f"FAIL {a.endpoint}: not reachable ({e})")
        return 1
    get = s3("GET", a.endpoint, bucket, key, access, secret)
    same = get[0] == 200 and get[1] == body
    dele = s3("DELETE", a.endpoint, bucket, key, access, secret)
    ms = (time.monotonic() - t0) * 1000
    print(f"{'OK  ' if put[0] == 200 and same and dele[0] == 204 else 'FAIL'} {a.endpoint} bucket={bucket}: "
          f"PUT {put[0]}, GET {get[0]} ({'same 4096 bytes back' if same else 'MISMATCH'}), DELETE {dele[0]}, {ms:.0f} ms")
    if put[0] != 200:
        print("  server said:", put[1][:300].decode(errors="replace"))
    return 0 if put[0] == 200 and same else 1


if __name__ == "__main__":
    sys.exit(main())
