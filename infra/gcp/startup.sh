#!/usr/bin/env bash
# VM startup script for the public and confidential pools (runs as root on every boot).
# Reads its settings from instance metadata (set by public_pool.sh / confidential_pool.sh):
#   vc-pool, vc-worker-image, vc-laptop-ip, vc-redis-password, ts-authkey,
#   vc-stub-task-seconds, optional vc-ghcr-user + vc-ghcr-token.
# Progress lines start with "vc-startup:" (see them with get-serial-port-output). Secrets are never echoed.
set -uo pipefail
log() { echo "vc-startup: $(date -u +%H:%M:%S) $*" >&2; }   # the guest agent copies this to the serial console
md() { curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/$1"; }
attr() { md "attributes/$1"; }

POOL="$(attr vc-pool)"; IMAGE="$(attr vc-worker-image)"; LAPTOP="$(attr vc-laptop-ip)"
NAME="$(md name)"
log "boot: instance=$NAME pool=$POOL image=$IMAGE"
# Confidential VMs: show that the guest kernel runs with AMD SEV memory encryption.
SEV="$(dmesg 2>/dev/null | grep -m1 -iE 'Memory Encryption Features active|SEV' | sed 's/^\[[^]]*\] *//')"
log "memory encryption: ${SEV:-none reported by the kernel (not a confidential VM)}"

# 1. Docker (skipped on reboots, e.g. a confidential VM being started again)
if ! command -v docker >/dev/null; then
  log "installing docker"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq docker.io >/dev/null
  systemctl enable --now docker
fi
log "docker ready"

# 2. Tailscale: join the tailnet as vc-pub-<suffix> / vc-conf-<n>
if ! command -v tailscale >/dev/null; then
  log "installing tailscale"
  curl -fsSL https://tailscale.com/install.sh | sh >/dev/null 2>&1
fi
case "$POOL" in
  public) TSNAME="vc-pub-${NAME##*-}" ;;
  confidential) TSNAME="vc-conf-${NAME##*-}" ;;
  *) TSNAME="$NAME" ;;
esac
if ! tailscale status >/dev/null 2>&1; then
  tailscale up --authkey="$(attr ts-authkey)" --hostname="$TSNAME" --accept-dns=false >/dev/null 2>&1 \
    || log "ERROR: tailscale up failed"
fi
log "tailscale: $(tailscale ip -4 2>/dev/null | head -1) as $TSNAME"

# 3. Can we reach the laptop's Redis over the tailnet?
for i in $(seq 1 30); do
  if timeout 2 bash -c ">/dev/tcp/$LAPTOP/6379" 2>/dev/null; then log "laptop redis reachable"; break; fi
  [[ $i == 30 ]] && log "WARNING: laptop redis $LAPTOP:6379 not reachable yet (worker will keep retrying)"
  sleep 2
done

# 4. Pull and run the worker
if GTOKEN="$(attr vc-ghcr-token 2>/dev/null)" && [[ -n "$GTOKEN" ]]; then
  echo "$GTOKEN" | docker login ghcr.io -u "$(attr vc-ghcr-user)" --password-stdin >/dev/null 2>&1 \
    && log "ghcr login ok" || log "ERROR: ghcr login failed"
fi
log "pulling $IMAGE"
until docker pull -q "$IMAGE" >/dev/null 2>&1; do log "pull failed, retrying in 10s"; sleep 10; done
log "image pulled"

docker rm -f vc-worker >/dev/null 2>&1 || true
mkdir -p /var/lib/vc-blobs && chown 10001 /var/lib/vc-blobs   # both images run as uid 10001
docker run -d --name vc-worker --restart unless-stopped --network host --stop-timeout 25 \
  -e REDIS_URL="redis://:$(attr vc-redis-password)@$LAPTOP:6379/0" \
  -e CONTROL_URL="http://$LAPTOP:8000" \
  -e STUB_TASK_SECONDS="$(attr vc-stub-task-seconds 2>/dev/null || echo 5)" \
  -e BLOB_DIR=/blobs -e S3_ENDPOINT="http://$LAPTOP:9000" \
  -v /var/lib/vc-blobs:/blobs \
  "$IMAGE" --pool "$POOL" --id "$NAME" >/dev/null \
  && log "worker started (pool=$POOL id=$NAME)" || log "ERROR: docker run failed"
