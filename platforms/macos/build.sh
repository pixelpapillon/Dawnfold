#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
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
swift Icon.swift "$stage/Dawnfold.iconset"
iconutil -c icns "$stage/Dawnfold.iconset" -o "$resources/Dawnfold.icns"
swiftc -target "$(uname -m)-apple-macos14.0" -O Sources/*.swift -o "$app/Contents/MacOS/Dawnfold"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
ditto "$app" "$output_stage/Dawnfold.app"
codesign --verify --strict "$output_stage/Dawnfold.app"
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
