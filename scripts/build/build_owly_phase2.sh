#!/usr/bin/env bash
# Build static ARM64 (aarch64-unknown-linux-musl) owly with Phase 2 upgrades
# (2SS HT, VHT 80 MHz TLV 17, dynamic Ch 6 -> 5 GHz 80 MHz demand-hopping).
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
WORK_DIR="${WORK_DIR:-$HOME/owly-work}"
OUT_DIR="${OUT_DIR:-$REPO_ROOT/out-owly}"
OMDROP_OWL_URL="${OMDROP_OWL_URL:-https://github.com/t4t5/omdrop-owl.git}"
OMDROP_OWL_COMMIT="e7041f5f1cd5837d21b70f430ebd3777f9f5e1e0"

mkdir -p "$WORK_DIR/src" "$OUT_DIR"

rustup target add aarch64-unknown-linux-musl >/dev/null 2>&1 || true

SRC_DIR="$WORK_DIR/src/omdrop-owl"
if [[ ! -d "$SRC_DIR/.git" ]]; then
  git clone --filter=blob:none --no-checkout "$OMDROP_OWL_URL" "$SRC_DIR"
fi
git -C "$SRC_DIR" fetch --depth=1 origin "$OMDROP_OWL_COMMIT" || true
git -C "$SRC_DIR" checkout -f "$OMDROP_OWL_COMMIT"
git -C "$SRC_DIR" clean -fd

for p in \
  0003-omdrop-owl-musl-renameat2.patch \
  0004-omdrop-owl-android-standalone.patch \
  0005-owly-mdns-periodic-reannounce.patch \
  0008-owly-live-photo-capabilities.patch; do
  sed -i 's/\r$//' "$REPO_ROOT/patches/$p"
  git -C "$SRC_DIR" apply "$REPO_ROOT/patches/$p"
done

sed -i 's/\r$//' "$REPO_ROOT/patches/0007-owly-android-progress-and-large-transfers.patch"
git -C "$SRC_DIR" apply \
  --exclude=crates/owly-airdrop/src/driver/receiver.rs \
  --exclude=crates/owly-airdrop/src/proto/receiver.rs \
  "$REPO_ROOT/patches/0007-owly-android-progress-and-large-transfers.patch"

sed -i 's/\r$//' "$REPO_ROOT/scripts/build/apply_phase2_owly.py"
python3 "$REPO_ROOT/scripts/build/apply_phase2_owly.py" "$SRC_DIR"

cd "$SRC_DIR"
echo "=== Running owly-awdl unit tests ==="
cargo test -p owly-awdl --lib

echo "=== Building static aarch64-unknown-linux-musl owly ==="
CLANG_BIN="${CLANG_BIN:-$(command -v clang-18 || command -v clang)}"
AR_BIN="${AR_BIN:-$(command -v llvm-ar-18 || command -v llvm-ar)}"

CC_aarch64_unknown_linux_musl="$CLANG_BIN" \
CFLAGS_aarch64_unknown_linux_musl="--target=aarch64-unknown-linux-musl" \
AR_aarch64_unknown_linux_musl="$AR_BIN" \
CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUSTFLAGS="-C linker=rust-lld -C linker-flavor=ld.lld -C target-feature=+crt-static -C link-self-contained=yes" \
  cargo build --release --target aarch64-unknown-linux-musl -p owly-cli

cp "target/aarch64-unknown-linux-musl/release/owly" "$OUT_DIR/owly-aarch64-musl"
(cd "$OUT_DIR" && sha256sum owly-aarch64-musl > SHA256SUMS.txt)
ls -lh "$OUT_DIR"
cat "$OUT_DIR/SHA256SUMS.txt"
