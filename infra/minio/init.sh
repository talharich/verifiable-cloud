#!/usr/bin/env bash
# One-shot compose step (minio-init, INTEGRATION_ISSUES #16): the bucket, plus one MinIO user per pool
# that may only read and write objects under its own pool's prefix:
#
#   user (= access key)   secret (infra/.env)          may GetObject / PutObject on
#   vc-private            MINIO_SECRET_PRIVATE         vc-blobs/private/*        laptop compose workers
#   vc-confidential       MINIO_SECRET_CONFIDENTIAL    vc-blobs/confidential/*   vc-conf-N VMs
#   vc-public             MINIO_SECRET_PUBLIC          vc-blobs/public/*         vc-public-xxxx Spot VMs
#
# Keys are <pool>/jobs/<job_id>/... (contracts addition 12). A worker only gets and puts objects (worker/src/blob.rs);
# it never lists or deletes, so neither is allowed. A missing key answers 403, not 404: vc-worker treats both
# as "not there" (issue 18 check). The control plane uses the root user (laptop only).
# Re-running is safe: the bucket is kept, policies are overwritten, the users' secrets are set again.
# Secrets come from the environment and are never printed.
set -euo pipefail
for v in MINIO_ROOT_USER MINIO_ROOT_PASSWORD MINIO_BUCKET MINIO_SECRET_PRIVATE MINIO_SECRET_CONFIDENTIAL MINIO_SECRET_PUBLIC; do
  [[ -n "${!v:-}" ]] || { echo "minio-init: $v is empty (set it in infra/.env)" >&2; exit 1; }
done
mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc mb --ignore-existing "local/$MINIO_BUCKET"
umask 077
for pool in private confidential public; do
  secret_var="MINIO_SECRET_${pool^^}"
  cat >"/tmp/vc-$pool.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Action": ["s3:GetObject", "s3:PutObject"],
  "Resource": ["arn:aws:s3:::$MINIO_BUCKET/$pool/*"]}]}
EOF
  mc admin policy create local "vc-$pool" "/tmp/vc-$pool.json" >/dev/null
  # the secret goes to mc on stdin, not on its command line
  printf '%s\n' "${!secret_var}" | mc admin user add local "vc-$pool" >/dev/null
  # attach is refused if already attached: detach first (ignore "not attached")
  mc admin policy detach local "vc-$pool" --user "vc-$pool" >/dev/null 2>&1 || true
  mc admin policy attach local "vc-$pool" --user "vc-$pool" >/dev/null
  echo "user vc-$pool: GetObject/PutObject on $MINIO_BUCKET/$pool/* only"
done
echo "bucket $MINIO_BUCKET ready"
