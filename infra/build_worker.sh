#!/usr/bin/env bash
# Build Part 1's real vc-worker image on a small machine, with cargo parallelism capped so the
# Rust/RISC Zero compile fits in memory. worker/Dockerfile is NOT edited: this script writes a copy
# to infra/.run/worker.capped.Dockerfile with one extra build-stage line
#     ENV CARGO_BUILD_JOBS=<JOBS>
# right before the `cargo build` step (so the cached base + toolchain layers are reused). The
# runtime stage, binaries and guest ELFs are what worker/Dockerfile produces; only build speed changes.
#
#   infra/build_worker.sh [IMAGE]       start the build detached, then show a live status line
#                                       (Ctrl-C stops watching, not the build)
#   infra/build_worker.sh --status      watch the running/last build again
#   JOBS=2 (default)                    cargo jobs inside the build
#
# Default IMAGE: ghcr.io/<GHCR_USER>/vc-worker:<short git sha>. Refuses if worker/ or guests/ have
# uncommitted changes, so the tag names exactly the source it was built from. Build only: push it
# with `docker push IMAGE` (or infra/push_image.sh) when ready.
# Logs: infra/.run/build_worker.log (docker output), build_mem.log (memory every 5 s),
#       build_worker.rc (exit code when done), build_worker.pid.
set -euo pipefail
source "$(dirname "$0")/lib.sh"; load_env; require GHCR_USER
RUN="$INFRA_DIR/.run"; mkdir -p "$RUN"
LOG="$RUN/build_worker.log"; MEM="$RUN/build_mem.log"; RC="$RUN/build_worker.rc"; PIDF="$RUN/build_worker.pid"
JOBS="${JOBS:-2}"

status_loop() {
  local t0 el last mem
  t0=$(stat -c %Y "$LOG" 2>/dev/null || date +%s)
  echo "watching $LOG (Ctrl-C stops watching only)"
  while :; do
    el=$(( $(date +%s) - t0 ))
    last=$(grep -aoE '(Compiling [^ ]+ v[^ ]+|#[0-9]+ \[[^]]+\][^\r]{0,40}|ERROR.*|naming to .*)' "$LOG" 2>/dev/null | tail -1 || true)
    mem=$(tail -1 "$MEM" 2>/dev/null | cut -d' ' -f2- || true)
    printf '\r[%02d:%02d] %-55.55s | %s ' $((el/60)) $((el%60)) "${last:-starting}" "$mem"
    if [[ -f "$RC" ]]; then
      echo; echo "== build finished: exit $(cat "$RC")"; tail -3 "$LOG"; return 0
    fi
    if [[ -f "$PIDF" ]] && ! kill -0 "$(cat "$PIDF")" 2>/dev/null; then
      echo; echo "== build process gone without an exit code (killed?). Last lines:"; tail -5 "$LOG"; return 1
    fi
    sleep 5
  done
}

if [[ "${1:-}" == --status ]]; then status_loop; exit; fi

# ---- the detached part: actually build -------------------------------------------------------
if [[ "${1:-}" == --run ]]; then
  image="$2"; df="$3"; sha="$4"
  ( while sleep 5; do
      free -m | awk -v t="$(date +%T)" '/^Mem:/{u=$3;a=$7} /^Swap:/{s=$3} END{printf "%s used=%dMB avail=%dMB swap=%dMB\n",t,u,a,s}'
    done >>"$MEM" ) &
  mp=$!
  trap 'kill $mp 2>/dev/null' EXIT
  set +e
  docker build --progress=plain -f "$df" \
    --label org.opencontainers.image.revision="$sha" \
    --label org.opencontainers.image.source=https://github.com/talharich/verifiable-cloud \
    -t "$image" "$REPO_DIR" >>"$LOG" 2>&1
  rc=$?
  echo "$rc" >"$RC"
  [[ $rc == 0 ]] && echo "== built $image from $sha (CARGO_BUILD_JOBS=$JOBS)" >>"$LOG"
  exit $rc
fi

# ---- start ---------------------------------------------------------------------------------
if [[ -f "$PIDF" ]] && kill -0 "$(cat "$PIDF")" 2>/dev/null && [[ ! -f "$RC" ]]; then
  echo "a build is already running (pid $(cat "$PIDF")); showing it"; status_loop; exit
fi
docker info >/dev/null 2>&1 || { echo "Docker is not running (start Docker Desktop, WSL integration on)" >&2; exit 1; }
if [[ -n "$(git -C "$REPO_DIR" status --porcelain -- worker guests)" ]]; then
  echo "worker/ or guests/ have uncommitted changes; the image tag would not match the source. Commit or stash first." >&2
  exit 1
fi
sha="$(git -C "$REPO_DIR" rev-parse --short=12 HEAD)"
user="$(tr '[:upper:]' '[:lower:]' <<<"$GHCR_USER")"
image="${1:-ghcr.io/$user/vc-worker:$sha}"
[[ "$image" != *stub* ]] || { echo "real image name must not contain 'stub'" >&2; exit 1; }

df="$RUN/worker.capped.Dockerfile"
awk -v j="$JOBS" '/^RUN cd worker && cargo build/ { print "ENV CARGO_BUILD_JOBS=" j; n++ } { print } END { exit n != 1 }' \
  "$REPO_DIR/worker/Dockerfile" >"$df" \
  || { echo "worker/Dockerfile changed: no single 'RUN cd worker && cargo build' line to cap; update infra/build_worker.sh" >&2; exit 1; }

# keep earlier logs
for f in "$LOG" "$MEM"; do
  if [[ -s "$f" ]]; then n=1; while [[ -e "${f%.log}.$n.log" ]]; do n=$((n+1)); done; mv "$f" "${f%.log}.$n.log"; fi
done
rm -f "$RC"
{ echo "== $(date -Is) building $image from commit $sha, worker/Dockerfile + ENV CARGO_BUILD_JOBS=$JOBS"
  echo "== docker memory: $(docker info --format '{{.MemTotal}}' | awk '{printf "%.1f GiB", $1/1073741824}'), cpus $(docker info --format '{{.NCPU}}')"; } >"$LOG"
setsid nohup "$0" --run "$image" "$df" "$sha" >/dev/null 2>&1 < /dev/null &
echo $! >"$PIDF"
echo "started build (pid $!) of $image; log infra/.run/build_worker.log"
status_loop
