#!/usr/bin/env python3
"""Write infra/.run/control.yaml: Part 2's control/config.yaml with the laptop's compose values.

control/ is not edited. Its code reads VC_CONFIG, so compose points that at this generated copy.
Overrides (everything else is Eisha's file unchanged):
  redis_url   redis://:<REDIS_PASSWORD>@redis:6379/0   (compose Redis has a password)
  db_url      sqlite:////data/vc.db                     (-> infra/.run/control-data/vc.db for the dashboard)
  blob_backend local, blob_dir /blobs                   (shared volume with the private workers; vc-worker
                                                         has no S3 backend yet)
  s3_*, bucket MinIO in compose, MINIO_* creds, MINIO_BUCKET (used only if blob_backend is switched to s3)
  api_url     http://127.0.0.1:8000  (Eisha's CLI and e3 script, run from WSL with VC_CONFIG=infra/.run/control.yaml)
The output holds the Redis password: infra/.run/ is gitignored. Never printed.
"""
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vc_common import INFRA, REPO, load_env  # noqa: E402

cfg_env = load_env()
src = yaml.safe_load((REPO / "control" / "config.yaml").read_text())
src.update({
    "redis_url": f"redis://:{cfg_env['REDIS_PASSWORD']}@redis:6379/0",
    "db_url": "sqlite:////data/vc.db",
    "blob_backend": os.environ.get("CONTROL_BLOB_BACKEND", "local"),
    "blob_dir": "/blobs",
    "s3_endpoint": "http://minio:9000",
    "s3_access_key": cfg_env["MINIO_ROOT_USER"],
    "s3_secret_key": cfg_env["MINIO_ROOT_PASSWORD"],
    "bucket": cfg_env.get("MINIO_BUCKET") or "vc-blobs",
    "api_url": "http://127.0.0.1:8000",   # for control.cli / bench/e3_dry.py run from WSL with VC_CONFIG
})
out = INFRA / ".run" / "control.yaml"
out.parent.mkdir(parents=True, exist_ok=True)
data_dir = INFRA / ".run" / "control-data"
data_dir.mkdir(parents=True, exist_ok=True)
os.chmod(data_dir, 0o777)  # the API container runs as uid 10001
out.write_text(yaml.safe_dump(src, sort_keys=False))
os.chmod(out, 0o644)
print(f"wrote {out.relative_to(REPO)} (blob_backend={src['blob_backend']}, mode={src['mode']}); DB -> {data_dir.relative_to(REPO)}/vc.db")
