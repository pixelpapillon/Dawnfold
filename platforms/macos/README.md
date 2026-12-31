# Dawnfold for macOS

The Mac sidebar is an AppKit panel with a WKWebView reader. Click the tab at the right edge to unfold the paper. Drag the tab to move it. The menu bar coffee cup also toggles the panel.

## Install the preview

On macOS 14 or later, drag Dawnfold into Applications and open it. The preview includes a bundled Python 3.13 runtime. It uses ad-hoc signing and has no Apple notarization ticket. If your Mac declines to open it, build locally. [Download the Apple Silicon disk image](https://github.com/pixelpapillon/Dawnfold/releases/download/v0.6.1-mac.1/Dawnfold-macOS-AppleSilicon.dmg)

## Install from the checkout

On an Apple Silicon Mac with macOS 14+ and the Swift 6.4 command line tools, run this from the repository root.

```sh
bash platforms/macos/install.sh
```

The installer downloads a pinned [Python Build Standalone](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215) archive and checks its SHA-256 before extracting it. It builds and verifies the bundle, installs it in `~/Applications` and opens the paper. It refuses to replace an app in either Applications folder. If tools are missing, install them with `xcode-select --install` first.

To build without installing, run `bash platforms/macos/build.sh --bundle`. To use an existing Python 3.11+ interpreter, omit `--bundle`. The source build looks for `DAWNFOLD_PYTHON`, Homebrew, `/usr/local/bin` and `/usr/bin` in that order.

## First launch

- **Read today's paper** uses public feeds. Press Esc to close a dialog or fold the paper away.
- **Choose an assistant** opens a project picker. Choose Codex, Claude Code or OpenCode and one folder. Selecting a folder fills in the path. **Connect folder** starts reading that project's activity. **Use project interests in Today** is a separate switch.
- **Set up a model** opens the optional [reading model settings](../../docs/model-integration.md). Choose local Ollama or a cloud API. Pasted keys last for the current service session unless you choose to store the key in Keychain.

Right-click the tab for browser access, reconnect and quit. The app uses the same local database as the CLI at `~/.local/share/PatchCue/news.sqlite3`. It starts its own loopback service when port 8765 is free and stops only the service it started.

## Package a build

Run `bash platforms/macos/package.sh` to build the disk image and checksum in `platforms/macos/build/`. The default signature is ad-hoc. For distribution, supply a valid Developer ID Application identity through `DAWNFOLD_SIGN_IDENTITY`, then complete [Apple notarization](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution) and validate the final image. Recompute the checksum after stapling.
