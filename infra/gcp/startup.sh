#!/usr/bin/env bash
# VM startup script for the public and confidential pools (runs as root on every boot).
# Reads its settings from instance metadata (set by public_pool.sh / confidential_pool.sh):
#   vc-pool, vc-worker-image, vc-laptop-ip, vc-redis-user + vc-redis-password (this pool only), ts-authkey,
#   vc-s3-bucket + vc-s3-access-key + vc-s3-secret-key (this pool's MinIO user: <bucket>/<pool>/* only, #16),
#   vc-stub-task-seconds, optional vc-ghcr-user + vc-ghcr-token.
# The worker's secrets reach the container through /run/vc-worker.env (tmpfs, root 0600, rewritten every boot)
# and --env-file, so they are not on any command line (ps) on the VM.
# Progress lines start with "vc-startup:" (see them with get-serial-port-output). Secrets are never echoed.
# The worker container uses --restart on-failure, NOT unless-stopped/always: Docker then restarts a
# crashed worker but never starts the old container by itself at boot. (With unless-stopped, a restarted
# VM's old container came back before this script, took a task, and was killed by the `docker rm -f`
# below: infra/results/autoscale_live_stub_findings.md.) Only this script starts a worker after a boot.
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
# Evidence for the restart case: which containers exist / run before this script touches anything.
for c in $(docker ps -aq 2>/dev/null); do
  log "container at boot: $(docker inspect -f '{{.Name}} state={{.State.Status}} started={{.State.StartedAt}} restart={{.HostConfig.RestartPolicy.Name}}' "$c" 2>/dev/null)"
done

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
umask 077
{ echo "REDIS_URL=redis://$(attr vc-redis-user):$(attr vc-redis-password)@$LAPTOP:6379/0"
  echo "AWS_ACCESS_KEY_ID=$(attr vc-s3-access-key)"
  echo "AWS_SECRET_ACCESS_KEY=$(attr vc-s3-secret-key)"
} >/run/vc-worker.env
umask 022
docker run -d --name vc-worker --restart on-failure --network host --stop-timeout 25 \
  --env-file /run/vc-worker.env \
  -e CONTROL_URL="http://$LAPTOP:8000" \
  -e STUB_TASK_SECONDS="$(attr vc-stub-task-seconds 2>/dev/null || echo 5)" \
  -e BLOB_BACKEND=s3 -e S3_ENDPOINT="http://$LAPTOP:9000" -e S3_BUCKET="$(attr vc-s3-bucket)" \
  -e BLOB_DIR=/blobs -v /var/lib/vc-blobs:/blobs \
  "$IMAGE" --pool "$POOL" --id "$NAME" >/dev/null \
  && log "worker started (pool=$POOL id=$NAME, restart=on-failure)" || log "ERROR: docker run failed"

# Copy the worker's own log lines to the serial console ("vc-worker: ..."), any redis:// password masked,
# so get-serial-port-output shows what the worker did without SSH. Its own systemd unit: a plain background
# job is killed by systemd when this startup-script service ends.
systemctl stop vc-worker-log >/dev/null 2>&1 || true
systemd-run --unit=vc-worker-log --collect --quiet bash -c \
  'docker logs -f vc-worker 2>&1 | sed -u -E "s#(redis://)[^@ ]*@#\1***@#g; s/^/vc-worker: /" >/dev/ttyS0' \
  && log "worker log copied to the serial console (unit vc-worker-log)" || log "WARNING: could not start the worker log copier"
