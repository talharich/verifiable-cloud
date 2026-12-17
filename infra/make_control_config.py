#!/usr/bin/env python3
"""Write infra/.run/control.yaml: Part 2's control/config.yaml with the laptop's compose values.

control/ is not edited. Its code reads VC_CONFIG, so compose points that at this generated copy.
Overrides (everything else is Eisha's file unchanged):
  redis_url   redis://:<REDIS_PASSWORD>@redis:6379/0   (compose Redis has a password)
  db_url      sqlite:////data/vc.db                     (-> infra/.run/control-data/vc.db for the dashboard)
  blob_backend BLOB_BACKEND from the shell or infra/.env, default s3 (the compose MinIO; the workers use the
               same value: compose passes BLOB_BACKEND to them, VMs always use s3). local = blob_dir /blobs,
               the volume shared with the compose workers (old fallback, laptop-only pools)
  s3_*, bucket MinIO in compose, MINIO_ROOT_* creds (the control plane is the only root user), MINIO_BUCKET
  (api_url is not overridden any more: control/config.yaml defaults to port 8000 since Part 2's fix of
   INTEGRATION_ISSUES #6; VC_API_URL overrides it where needed)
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
    "blob_backend": os.environ.get("BLOB_BACKEND") or cfg_env.get("BLOB_BACKEND") or "s3",
    "blob_dir": "/blobs",
    "s3_endpoint": "http://minio:9000",
    "s3_access_key": cfg_env["MINIO_ROOT_USER"],
    "s3_secret_key": cfg_env["MINIO_ROOT_PASSWORD"],
    "bucket": cfg_env.get("MINIO_BUCKET") or "vc-blobs",
})
out = INFRA / ".run" / "control.yaml"
out.parent.mkdir(parents=True, exist_ok=True)
data_dir = INFRA / ".run" / "control-data"
data_dir.mkdir(parents=True, exist_ok=True)
os.chmod(data_dir, 0o777)  # the API container runs as uid 10001
out.write_text(yaml.safe_dump(src, sort_keys=False))
os.chmod(out, 0o644)
print(f"wrote {out.relative_to(REPO)} (blob_backend={src['blob_backend']}, mode={src['mode']}); DB -> {data_dir.relative_to(REPO)}/vc.db")
