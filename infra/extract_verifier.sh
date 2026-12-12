#!/usr/bin/env bash
# Copy vc-verify and the image's programs.json out of the real worker image into infra/.run/vc/,
# so the verifier page and the bench receipt checks use exactly the image IDs the workers prove with.
#   infra/extract_verifier.sh [IMAGE]        (default: $WORKER_IMAGE, which must be a real vc-worker image)
set -euo pipefail
source "$(dirname "$0")/lib.sh"; load_env
img="${1:-$WORKER_IMAGE}"
[[ "$img" != *stub* ]] || { echo "$img is the stub image (no vc-verify in it); pass the real vc-worker image" >&2; exit 1; }
out="$INFRA_DIR/.run/vc"; mkdir -p "$out"
c=$(docker create "$img")
trap 'docker rm "$c" >/dev/null' EXIT
docker cp "$c:/usr/local/bin/vc-verify" "$out/vc-verify"
docker cp "$c:/opt/vc/guests/programs.json" "$out/programs.json"
chmod 644 "$out/programs.json"   # 0600 in the image (INTEGRATION_ISSUES #10); readable for compose.programs-fix.yml
echo "vc-verify + programs.json from $img -> infra/.run/vc/"
"$out/vc-verify" 2>&1 | head -1 || true
jq -r '.[] | "  \(.name)  image ID \(.image_id[:16])..."' "$out/programs.json"
