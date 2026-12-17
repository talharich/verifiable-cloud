#!/usr/bin/env bash
# Access matrix of the per-pool MinIO users (INTEGRATION_ISSUES #16), local compose only, free.
# Run from the laptop: infra/minio/access_check.sh   (needs the compose stack up; secrets from infra/.env,
# never printed). The root user first writes one object under each prefix, then every pool user tries
# to GET it, PUT next to it, and LIST the bucket. Test objects are removed at the end.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
IMG=cgr.dev/chainguard/minio-client@sha256:968e5d0384070b670a1042207aed7f86eece5fb9e0f7cb5cfa81c9decb6b60e3
docker run --rm -i --network vc_default -e HOME=/tmp -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD \
  -e MINIO_SECRET_PRIVATE -e MINIO_SECRET_CONFIDENTIAL -e MINIO_SECRET_PUBLIC -e B="${MINIO_BUCKET:-vc-blobs}" \
  --entrypoint /usr/bin/bash "$IMG" -s <<'EOF'
set -u
mc alias set root http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
for p in private confidential public; do v="MINIO_SECRET_${p^^}"; mc alias set "$p" http://minio:9000 "vc-$p" "${!v}" >/dev/null; done
T=acl-check-$$
for pre in private/jobs confidential/jobs public/jobs jobs; do echo root | mc pipe "root/$B/$pre/$T/obj.bin" >/dev/null; done
r() { local out; if out=$("$@" 2>&1 </dev/null); then echo ok; else
        shopt -s nocasematch; [[ $out == *"access denied"* || $out == *accessdenied* || $out == *"insufficient permissions"* ]] && echo DENIED || echo "ERR(${out:0:40})"; fi; }
printf '%-38s %-8s %-16s %-16s %-16s\n' "key (prefix tried)" op vc-private vc-confidential vc-public
for pre in private/jobs confidential/jobs public/jobs jobs; do
  for op in GET PUT; do
    row=()
    for u in private confidential public; do
      if [[ $op == GET ]]; then row+=("$(r mc cat "$u/$B/$pre/$T/obj.bin")")
      else row+=("$(r mc cp /etc/hostname "$u/$B/$pre/$T/by-$u.bin")"); fi
    done
    printf '%-38s %-8s %-16s %-16s %-16s\n' "$B/$pre/<job>/..." "$op" "${row[@]}"
  done
done
row=(); for u in private confidential public; do row+=("$(r mc ls "$u/$B/")"); done
printf '%-38s %-8s %-16s %-16s %-16s\n' "$B/ (whole bucket)" LIST "${row[@]}"
row=(); for u in private confidential public; do row+=("$(r mc rm "$u/$B/$u/jobs/$T/obj.bin")"); done
printf '%-38s %-8s %-16s %-16s %-16s\n' "own pool's object" DELETE "${row[@]}"
row=(); for u in private confidential public; do row+=("$(r mc admin user list "$u")"); done
printf '%-38s %-8s %-16s %-16s %-16s\n' "admin API (user list)" ADMIN "${row[@]}"
for pre in private/jobs confidential/jobs public/jobs jobs; do mc rm -r --force "root/$B/$pre/$T" >/dev/null 2>&1; done
echo "test objects removed"
EOF
