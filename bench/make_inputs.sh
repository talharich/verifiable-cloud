#!/usr/bin/env bash
# Builds the guest input files E3 (and vc submit) send, using Part 1's own input writers.
#   bench/inputs/hash_loop.bin           u32 loop count, little-endian (100 loops = 1 segment at po2 19)
#   bench/inputs/agent_safety_check.bin  honest rent transfer + guests/agent_safety/policy.json + the
#                                        classifier weights (guests/agent_safety/weights.json) as model bytes
# Run from the repo root after building guests/agent_safety (cargo build --release in that folder).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p bench/inputs

python3 -c 'import struct,sys; open("bench/inputs/hash_loop.bin","wb").write(struct.pack("<I", int(sys.argv[1])))' "${LOOPS:-100}"

HOST=guests/agent_safety/target/release/host
[ -x "$HOST" ] || { echo "build $HOST first: (cd guests/agent_safety && cargo build --release)"; exit 1; }
"$HOST" write-input demo/bank/tests/fixtures/safety_action.json guests/agent_safety/policy.json \
    guests/agent_safety/weights.json bench/inputs/agent_safety_check.bin

ls -l bench/inputs
