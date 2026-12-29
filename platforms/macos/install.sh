#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 || "$(sw_vers -productVersion | cut -d. -f1)" -lt 14 ]]; then
    echo "Use an Apple Silicon Mac with macOS 14 or later." >&2
    exit 1
fi
if ! xcode-select -p >/dev/null 2>&1; then
    echo "Install Apple's command line tools with xcode-select --install, then run this script again." >&2
    exit 1
fi
destination="$HOME/Applications/Dawnfold.app"
if [[ -e "$destination" || -L "$destination" || -e /Applications/Dawnfold.app ]]; then
    echo "Dawnfold is already installed. Open it from Finder or choose an upgrade in person." >&2
    exit 1
fi
bash build.sh --bundle
mkdir -p "$HOME/Applications"
stage=$(mktemp -d "$HOME/Applications/.dawnfold.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
ditto build/Dawnfold.app "$stage/Dawnfold.app"
codesign --verify --deep --strict "$stage/Dawnfold.app"
mv -n "$stage/Dawnfold.app" "$destination"
if [[ -e "$stage/Dawnfold.app" ]]; then
    echo "The destination changed while installing." >&2
    exit 1
fi
open "$destination" --args --open
printf 'Installed %s\n' "$destination"
