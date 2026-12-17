# Shared shell helpers for infra/*.sh and infra/gcp/*.sh. Source it; don't run it.
# Never echoes secret values.
INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$INFRA_DIR/.." && pwd)"

load_env() {
  if [[ ! -f "$INFRA_DIR/.env" ]]; then
    echo "missing infra/.env: run  cp infra/.env.example infra/.env  and fill it in" >&2
    exit 1
  fi
  set -a
  # shellcheck disable=SC1091
  source "$INFRA_DIR/.env"
  set +a
  : "${PROJECT_ID:?}" "${REGION:?}" "${ZONE:?}"
}

require() {  # require VAR... : fail with a clear message if any is empty (value never printed)
  local v missing=()
  for v in "$@"; do [[ -n "${!v:-}" ]] || missing+=("$v"); done
  if ((${#missing[@]})); then
    echo "set these in infra/.env first: ${missing[*]}" >&2
    exit 1
  fi
}

gc() { gcloud "$@" --project="$PROJECT_ID" --quiet; }

# Preflight before anything that will call gcloud unattended (live autoscaler, up.sh, kill switch):
# refuse if the login can't mint a token, and always say when the login file was last refreshed.
# (A university Workspace login can expire; the token itself is never printed.)
gcloud_login_check() {
  local f="${CLOUDSDK_CONFIG:-$HOME/.config/gcloud}/credentials.db" when
  if [[ -f "$f" ]]; then
    when="login file last refreshed $(date -r "$f" '+%Y-%m-%d %H:%M') ($(( ($(date +%s) - $(stat -c %Y "$f")) / 60 )) min ago)"
  else
    when="no login file at $f"
  fi
  if ! gcloud auth print-access-token --quiet >/dev/null 2>&1; then
    echo "REFUSING TO START: gcloud login is not valid ($when). Run: gcloud auth login" >&2
    return 1
  fi
  echo "gcloud login ok ($when)"
}

vcpus_of() { echo "${1##*-}"; }   # e2-standard-4 -> 4

confirm() {  # confirm "question" : skipped when ASSUME_YES=1
  [[ "${ASSUME_YES:-0}" == 1 ]] && return 0
  local ans
  read -r -p "$1 [y/N] " ans
  [[ "$ans" == y || "$ans" == Y || "$ans" == yes ]]
}

# Live status while waiting:  wait_until "label" TIMEOUT_S cmd...   (cmd prints a short state)
wait_until() {
  local label="$1" timeout="$2"; shift 2
  local t0=$SECONDS el state
  while :; do
    el=$((SECONDS - t0))
    if state="$("$@" 2>/dev/null)"; then
      printf '\r%-100s\n' "$(printf '[done] %02d:%02d  %s: %s' $((el/60)) $((el%60)) "$label" "$state")"
      return 0
    fi
    if ((el >= timeout)); then
      printf '\r%-100s\n' "$(printf '[TIMEOUT] %02d:%02d  %s: %s' $((el/60)) $((el%60)) "$label" "$state")"
      return 1
    fi
    local fill=$((el * 24 / timeout)); local bar; bar="$(printf '%*s' "$fill" '' | tr ' ' '#')$(printf '%*s' $((24-fill)) '' | tr ' ' '-')"
    printf '\r[%s] %02d:%02d / %02d:%02d  %s: %-40s' "$bar" $((el/60)) $((el%60)) $((timeout/60)) $((timeout%60)) "$label" "${state:-...}"
    sleep 3
  done
}

# Metadata shared by all VM startup scripts. Secrets go in instance metadata (visible to project
# members with compute access; fine for this student project, see infra/README.md).
# Each VM gets only its own pool's Redis user (INTEGRATION_ISSUES #17), never REDIS_PASSWORD, and only its
# own pool's MinIO user (#16: get/put on <bucket>/<pool>/* only), never MINIO_ROOT_*.
vm_metadata() {  # vm_metadata POOL
  local v pw="REDIS_PASSWORD_${1^^}" s3="MINIO_SECRET_${1^^}"
  for v in "$pw" "$s3"; do [[ -n "${!v:-}" ]] || { echo "$v is not set in infra/.env" >&2; exit 1; }; done
  for v in WORKER_IMAGE LAPTOP_TS_IP "$pw" "$s3" MINIO_BUCKET TS_AUTHKEY GHCR_READ_TOKEN; do
    [[ "${!v:-}" != *,* ]] || { echo "$v must not contain a comma (gcloud --metadata splits on commas)" >&2; exit 1; }
  done
  local m="vc-pool=$1,vc-worker-image=${WORKER_IMAGE},vc-laptop-ip=${LAPTOP_TS_IP}"
  m+=",vc-redis-user=vc-$1,vc-redis-password=${!pw},ts-authkey=${TS_AUTHKEY}"
  m+=",vc-s3-bucket=${MINIO_BUCKET:-vc-blobs},vc-s3-access-key=vc-$1,vc-s3-secret-key=${!s3}"
  m+=",vc-stub-task-seconds=${STUB_TASK_SECONDS:-5}"
  [[ -n "${GHCR_READ_TOKEN:-}" ]] && m+=",vc-ghcr-user=${GHCR_USER},vc-ghcr-token=${GHCR_READ_TOKEN}"
  echo "$m"
}

# Python with redis/httpx/streamlit: the repo venv if present.
if [[ -x "$REPO_DIR/.venv/bin/python" ]]; then PY="$REPO_DIR/.venv/bin/python"; else PY=python3; fi
