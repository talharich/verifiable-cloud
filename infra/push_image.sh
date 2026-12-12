#!/usr/bin/env bash
# Build and push the worker image to GHCR.
#   infra/push_image.sh            build infra/stub-worker -> $WORKER_IMAGE  (STUB, plumbing test only)
#   infra/push_image.sh real IMAGE build worker/Dockerfile (Part 1's real vc-worker) -> IMAGE
# Login: if not logged in, runs `docker login ghcr.io -u $GHCR_USER` which asks YOU for a token
# (classic PAT with write:packages). The token is never stored by this script.
set -euo pipefail
source "$(dirname "$0")/lib.sh"; load_env; require GHCR_USER WORKER_IMAGE

kind="${1:-stub}"
if [[ "$kind" == stub ]]; then
  image="$WORKER_IMAGE"
  [[ "$image" == *stub* ]] || { echo "WORKER_IMAGE ($image) has no 'stub' in its name; refusing to push the stub under a real-looking name" >&2; exit 1; }
  ctx="$INFRA_DIR/stub-worker"; dockerfile="$ctx/Dockerfile"
elif [[ "$kind" == real ]]; then
  image="${2:?usage: push_image.sh real ghcr.io/<user>/vc-worker:<tag>}"
  ctx="$REPO_DIR"; dockerfile="$REPO_DIR/worker/Dockerfile"
  echo "Real vc-worker build (Rust + RISC Zero toolchain): expect 20-40 min the first time."
else
  echo "usage: push_image.sh [stub | real IMAGE]" >&2; exit 2
fi
[[ "$image" == ghcr.io/* ]] || { echo "image must be ghcr.io/<user>/<name>:<tag> (got $image)" >&2; exit 1; }
[[ "$image" != *"<user>"* ]] || { echo "replace <user> in WORKER_IMAGE in infra/.env" >&2; exit 1; }

docker info >/dev/null 2>&1 || { echo "Docker is not running (start Docker Desktop, WSL integration on)" >&2; exit 1; }

echo "== building $image ($kind) from $dockerfile"
docker build -f "$dockerfile" -t "$image" "$ctx"

if ! docker push "$image" 2>/dev/null; then
  echo "== push refused: log in to ghcr.io as $GHCR_USER (paste a token with write:packages when asked)"
  docker login ghcr.io -u "$GHCR_USER"
  docker push "$image"
fi
echo "== pushed $image"
echo "   digest: $(docker inspect --format '{{index .RepoDigests 0}}' "$image" 2>/dev/null || echo '?')"
echo "   If VMs should pull without credentials: GitHub > your profile > Packages > $(basename "${image%%:*}") > Package settings > Change visibility > Public."
