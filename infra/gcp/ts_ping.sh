#!/usr/bin/env bash
# Wait for a pool VM to come online on the tailnet, then `tailscale ping` it from the laptop and say
# whether the path is DIRECT or relayed (DERP). Run it while the VM is booting, e.g. next to measure_boot.py.
#   infra/gcp/ts_ping.sh vc-pub- [TIMEOUT_S]      (hostname prefix: vc-pub- or vc-conf-)
set -uo pipefail
prefix="${1:?usage: ts_ping.sh HOSTNAME_PREFIX [TIMEOUT_S]}"; timeout_s="${2:-900}"
TS=tailscale; command -v tailscale.exe >/dev/null && TS=tailscale.exe   # WSL: use the Windows client
t0=$SECONDS; host=""
while ((SECONDS - t0 < timeout_s)); do
  host="$($TS status 2>/dev/null | tr -d '\r' | awk -v p="$prefix" '$2 ~ "^"p && $0 !~ /offline/ {print $2; exit}')"
  [[ -n "$host" ]] && break
  printf '\r%02d:%02d waiting for an online %s* peer ' $(((SECONDS-t0)/60)) $(((SECONDS-t0)%60)) "$prefix"; sleep 3
done
echo
[[ -n "$host" ]] || { echo "no online $prefix* peer within ${timeout_s}s"; exit 1; }
echo "== $host is online after $((SECONDS - t0)) s; tailscale ping (stops once direct):"
out="$($TS ping -c 15 "$host" 2>&1 | tr -d '\r')"; echo "$out"
if grep -q 'via DERP' <<<"$out" && ! grep -qE 'pong .* via [0-9.]+:[0-9]+' <<<"$out"; then
  echo "== RESULT: relayed only: $(grep -o 'via DERP([a-z]*)' <<<"$out" | sort -u | tr '\n' ' ')"
elif grep -qE 'pong .* via [0-9.]+:[0-9]+' <<<"$out"; then
  echo "== RESULT: DIRECT ($(grep -oE 'via [0-9.]+:[0-9]+' <<<"$out" | tail -1))$(grep -q DERP <<<"$out" && echo ', after first pongs via DERP')"
else echo "== RESULT: no pong"; fi
