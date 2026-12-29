#!/bin/bash
set -euo pipefail
if [[ "$(uname -m)" != arm64 ]]; then
    echo "The bundled runtime requires an Apple Silicon Mac." >&2
    exit 1
fi
version=20261215
asset="cpython-3.13.18+$version-aarch64-apple-darwin-install_only_stripped.tar.gz"
digest=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8
archive=${DAWNFOLD_RUNTIME_ARCHIVE:-"$1/$asset"}
if [[ -z "${DAWNFOLD_RUNTIME_ARCHIVE:-}" ]]; then
    url="https://github.com/astral-sh/python-build-standalone/releases/download/$version/$asset"
    curl -fLsS --proto '=https' --proto-redir '=https' --retry 2 -o "$archive" "$url"
fi
printf '%s  %s\n' "$digest" "$archive" | shasum -a 256 -c -
tar -xzf "$archive" -C "$1"
if [[ -z "${DAWNFOLD_RUNTIME_ARCHIVE:-}" ]]; then
    rm "$archive"
fi
# Retain the interpreter, standard library and distribution notices.
runtime="$1/python"
rm -rf "$runtime/include" "$runtime/lib/python3.13/site-packages/pip" \
    "$runtime/lib/python3.13/site-packages"/pip-*.dist-info
find "$runtime/bin" -type f ! -name python3.13 -delete
find "$runtime/bin" -type l ! -name python3 ! -name python -delete
"$runtime/bin/python3" -B -E -s -c 'import sqlite3, ssl, tomllib, xml.etree.ElementTree'
