#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
    "") ;;
    --bundle) ;;
    *) echo "Usage: bash build.sh [--bundle]" >&2; exit 2 ;;
esac
stage=$(mktemp -d "${TMPDIR:-/tmp}/dawnfold.XXXXXXXX")
mkdir -p build
output_stage=$(mktemp -d "$PWD/build/.dawnfold.XXXXXXXX")
trap 'rm -rf "$stage" "$output_stage"' EXIT
app="$stage/Dawnfold.app"
resources="$app/Contents/Resources"
mkdir -p "$app/Contents/MacOS" "$resources/patchcue/panel" "$stage/Dawnfold.iconset"
cp Info.plist "$app/Contents/"
cp ../../patchcue/*.py ../../patchcue/catalog.toml "$resources/patchcue/"
cp ../../patchcue/panel/* "$resources/patchcue/panel/"
cp ../../patchcue/panel/receipt-paper.webp "$resources/"
cp ../../LICENSE "$resources/"
if [[ "${1:-}" == "--bundle" ]]; then
    bash runtime.sh "$resources"
fi
swift Icon.swift "$stage/Dawnfold.iconset"
iconutil -c icns "$stage/Dawnfold.iconset" -o "$resources/Dawnfold.icns"
swiftc -target "$(uname -m)-apple-macos14.0" -O Sources/*.swift -o "$app/Contents/MacOS/Dawnfold"
identity=${DAWNFOLD_SIGN_IDENTITY:--}
sign_args=(--force --sign "$identity")
if [[ "$identity" != "-" ]]; then
    sign_args+=(--timestamp --options runtime)
fi
if [[ -d "$resources/python" ]]; then
    # Sign nested Mach-O code individually before sealing the enclosing bundle.
    while IFS= read -r -d '' binary; do
        codesign "${sign_args[@]}" "$binary"
    done < <(find "$resources/python" -type f \( -name '*.so' -o -name '*.dylib' -o -name python3.13 \) -print0)
fi
codesign "${sign_args[@]}" "$app"
codesign --verify --deep --strict "$app"
ditto "$app" "$output_stage/Dawnfold.app"
codesign --verify --deep --strict "$output_stage/Dawnfold.app"
if [ -d build/Dawnfold.app ]; then
    mv build/Dawnfold.app "$output_stage/Previous.app"
fi
if ! mv "$output_stage/Dawnfold.app" build/Dawnfold.app; then
    if [ -d "$output_stage/Previous.app" ]; then
        mv "$output_stage/Previous.app" build/Dawnfold.app
    fi
    exit 1
fi
printf 'Built %s\n' "$PWD/build/Dawnfold.app"
