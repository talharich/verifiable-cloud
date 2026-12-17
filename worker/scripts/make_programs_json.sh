#!/usr/bin/env bash
# Writes guests/programs.json: one entry per guest ELF found under guests/*/ (cargo-risczero projects).
# Each entry: name, ELF path (relative to guests/), image ID (computed by vc-imageid from the ELF).
# Usage: worker/scripts/make_programs_json.sh [--no-build]
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
GUESTS="$REPO/guests"
source "$HOME/.cargo/env" 2>/dev/null || true
export PATH="$HOME/.risc0/bin:$PATH"

IMAGEID="$REPO/worker/target/release/vc-imageid"
[[ -x "$IMAGEID" ]] || (cd "$REPO/worker" && cargo build --release --bin vc-imageid)

for proj in "$GUESTS"/*/; do
  [[ -d "$proj/methods" ]] || continue            # only cargo-risczero projects have guests
  if [[ "${1:-}" != "--no-build" ]]; then
    echo "building guests in ${proj#$REPO/}" >&2
    (cd "$proj" && cargo build --release -p methods >&2)
  fi
done

tmp="$(mktemp)"
echo "[" > "$tmp"
first=1
while IFS= read -r elf; do
  name="$(basename "$elf" .bin)"
  id="$("$IMAGEID" "$elf")"
  rel="${elf#$GUESTS/}"
  [[ $first -eq 1 ]] || echo "," >> "$tmp"
  first=0
  printf '  {"name": "%s", "elf": "%s", "image_id": "%s"}' "$name" "$rel" "$id" >> "$tmp"
  echo "  $name  $id" >&2
done < <(find "$GUESTS" -path '*/target/riscv-guest/*/riscv32im-risc0-zkvm-elf/release/*.bin' -type f | sort)
printf '\n]\n' >> "$tmp"
mv "$tmp" "$GUESTS/programs.json"
chmod 644 "$GUESTS/programs.json"   # mktemp makes it 0600; the image runs as a non-root user
echo "wrote $GUESTS/programs.json" >&2
