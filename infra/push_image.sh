#!/usr/bin/env bash
# Build and push a worker image to GHCR. WORKER_IMAGE in infra/.env picks which one pools run.
#   infra/push_image.sh                 stub: infra/stub-worker -> ghcr.io/<user>/vc-stub-worker:latest (PLUMBING ONLY)
#   infra/push_image.sh real [IMAGE]    Part 1's worker/Dockerfile -> IMAGE (default ghcr.io/<user>/vc-worker:latest)
#   BUILD_ONLY=1 infra/push_image.sh real   build and tag locally, don't push
# Login: if not logged in, runs `docker login ghcr.io -u $GHCR_USER` which asks YOU for a token
# (classic PAT with write:packages). The token is never stored by this script.
set -euo pipefail
source "$(dirname "$0")/lib.sh"; load_env; require GHCR_USER
user="$(tr '[:upper:]' '[:lower:]' <<<"$GHCR_USER")"

kind="${1:-stub}"
if [[ "$kind" == stub ]]; then
  image="${2:-ghcr.io/$user/vc-stub-worker:latest}"
  [[ "$image" == *stub* ]] || { echo "stub image name ($image) has no 'stub' in it; refusing to push the stub under a real-looking name" >&2; exit 1; }
  ctx="$INFRA_DIR/stub-worker"; dockerfile="$ctx/Dockerfile"
elif [[ "$kind" == real ]]; then
  image="${2:-ghcr.io/$user/vc-worker:latest}"
  [[ "$image" != *stub* ]] || { echo "real image name must not contain 'stub'" >&2; exit 1; }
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
if [[ "${BUILD_ONLY:-0}" == 1 ]]; then echo "== built $image (BUILD_ONLY=1: not pushed)"; exit 0; fi

if ! docker push "$image" 2>/dev/null; then
  echo "== push refused: log in to ghcr.io as $GHCR_USER (paste a token with write:packages when asked)"
  docker login ghcr.io -u "$GHCR_USER"
  docker push "$image"
fi
echo "== pushed $image"
echo "   digest: $(docker inspect --format '{{index .RepoDigests 0}}' "$image" 2>/dev/null || echo '?')"
echo "   Pools run it when WORKER_IMAGE=$image in infra/.env."
echo "   If VMs should pull without credentials: GitHub > your profile > Packages > $(basename "${image%%:*}") > Package settings > Change visibility > Public."
