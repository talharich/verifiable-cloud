#!/usr/bin/env bash
# VM shutdown script: Spot preemption / stop / delete gives ~30 s. Let the worker finish cleanly
# (it drops its heartbeat), then leave the tailnet.
echo "vc-shutdown: $(date -u +%H:%M:%S) stopping worker; containers: $(docker ps -a --format '{{.Names}} {{.Status}}' | tr '\n' ';')" > /dev/ttyS0 2>/dev/null || true
docker stop -t 25 vc-worker >/dev/null 2>&1 || true
echo "vc-shutdown: $(date -u +%H:%M:%S) worker stopped" > /dev/ttyS0 2>/dev/null || true
tailscale logout >/dev/null 2>&1 || true
