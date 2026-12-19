#!/bin/sh
# Entrypoint of the compose redis service (INTEGRATION_ISSUES #17): one Redis user per pool, so a
# worker can only touch its own pool's queue and its own heartbeat / processing keys. A public Spot VM
# can't read q:private or q:confidential (those messages carry the per-job AES key, enc_key_b64).
#
#   default        REDIS_PASSWORD               everything: control plane, autoscaler, recorder, push scripts
#   vc-private     REDIS_PASSWORD_PRIVATE       laptop compose workers
#   vc-confidential REDIS_PASSWORD_CONFIDENTIAL  vc-conf-N VMs
#   vc-public      REDIS_PASSWORD_PUBLIC        vc-public-xxxx Spot VMs
#
# Keys a worker uses (stub + vc-worker on main and on part1-integration-fixes):
#   q:<pool>             BLPOP (main), BLMOVE / LMOVE (branch, issue 8)
#   worker:<id>          SET .. EX 15 heartbeat, DEL on exit
#   processing:<id>      BLMOVE / LMOVE / LREM (branch)
# A worker id starts with its pool's VM name (Part 3 passes --id <vm name>; the default is
# <pool>-<host>-<pid>; the stub adds "stub-"), so the id prefix is the pool:
#   private: private-*   confidential: vc-conf-*   public: vc-public-*
# The file holds only SHA-256 hashes of the passwords and lives inside the container.
set -eu
for v in REDIS_PASSWORD REDIS_PASSWORD_PRIVATE REDIS_PASSWORD_CONFIDENTIAL REDIS_PASSWORD_PUBLIC; do
  eval "x=\${$v:-}"
  [ -n "$x" ] || { echo "start.sh: $v is empty (set it in infra/.env)" >&2; exit 1; }
done
h() { printf %s "$1" | sha256sum | cut -d' ' -f1; }
CMDS="-@all +ping +auth +hello +select +client|setname +client|setinfo +set +del +blpop +blmove +lmove +lrem"
user() {  # user POOL PASSWORD ID_PREFIX
  k="~q:$1"
  for p in "$3" "stub-$3"; do k="$k ~worker:$p* ~processing:$p*"; done
  echo "user vc-$1 on #$(h "$2") resetkeys $k resetchannels $CMDS"
}
umask 077
F=/tmp/users.acl
{
  echo "user default on #$(h "$REDIS_PASSWORD") ~* &* +@all"
  user private "$REDIS_PASSWORD_PRIVATE" private-
  user confidential "$REDIS_PASSWORD_CONFIDENTIAL" vc-conf-
  user public "$REDIS_PASSWORD_PUBLIC" vc-public-
} >"$F"
unset REDIS_PASSWORD_PRIVATE REDIS_PASSWORD_CONFIDENTIAL REDIS_PASSWORD_PUBLIC
exec redis-server --aclfile "$F" --appendonly no --save ""
