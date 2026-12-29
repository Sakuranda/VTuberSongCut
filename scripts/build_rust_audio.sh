#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../crates/songcut-audio"
case "${1:-host}" in
  host)
    cargo build --locked --release --target-dir target
    binary=target/release/songcut-audio
    ;;
  linux/amd64)
    target=x86_64-unknown-linux-gnu
    docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" \
      -e CARGO_HOME=/tmp/cargo -e RUSTFLAGS=-Ctarget-cpu=x86-64 \
      -v "$PWD:/src" -w /src rust:1-bookworm \
      cargo build --locked --release --target "$target"
    binary=target/$target/release/songcut-audio
    ;;
  *) echo "Usage: $0 [host|linux/amd64]" >&2; exit 2 ;;
esac

if command -v sha256sum >/dev/null; then
  sha256sum "$binary"
else
  shasum -a 256 "$binary"
fi
