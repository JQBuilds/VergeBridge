#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
rust_version=$(rustc -vV)
triple=$(awk '/^host: / { print $2 }' <<< "$rust_version")
: "${triple:?Could not determine the Rust host target}"
build="$root/target/spb-engine"
dist="$build/dist"
destination="$root/src-tauri/sidecar"
suffix=
case "$triple" in
    *-windows-*) suffix=.exe ;;
esac

"${SPB_PYTHON:-python3}" -m PyInstaller --clean --noconfirm --distpath "$dist" --workpath "$build/work" \
    "$root/spb-engine/spb_engine.spec"
mkdir -p -- "$destination"
binary="$destination/spb-engine-$triple$suffix"
cp -- "$dist/spb-engine$suffix" "$binary"
ls -l -- "$binary"
