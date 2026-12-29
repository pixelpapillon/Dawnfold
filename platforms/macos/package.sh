#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
bash build.sh --bundle
stage=$(mktemp -d "${TMPDIR:-/tmp}/dawnfold-disk.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/volume"
ditto build/Dawnfold.app "$stage/volume/Dawnfold.app"
ln -s /Applications "$stage/volume/Applications"
name=Dawnfold-macOS-AppleSilicon.dmg
hdiutil create -quiet -srcfolder "$stage/volume" -volname Dawnfold -format UDZO -fs HFS+ "$stage/$name"
hdiutil verify "$stage/$name"
mv "$stage/$name" "build/$name"
(cd build && shasum -a 256 "$name" > SHA256SUMS.txt)
