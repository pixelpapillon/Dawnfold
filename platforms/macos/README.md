# Dawnfold for macOS

The AppKit edge tab opens the shared Windows desktop reader at `/desktop`
in a native WKWebView. The Mac host adapts the collapse and reopen events.
Both desktop versions use the same HTML, CSS, JavaScript and paper texture.

## Build and run

Use macOS 14 or later, the Swift 6.4 command-line tools and Python 3.11 or later.
From the repository root:

```sh
bash platforms/macos/build.sh
open platforms/macos/build/Dawnfold.app
```

The build creates a locally signed app for the current architecture. It includes
the Python source, paper texture and icon. The interpreter is installed separately.
The app checks the local Dawnfold service on port 8765 and starts its own service
when the port is free. It looks for Python in `DAWNFOLD_PYTHON`, Homebrew,
`/usr/local/bin` and `/usr/bin`, in that order. The default database is
`~/.local/share/PatchCue/news.sqlite3`. Quit stops the service only if the app
started it.

## Reading

- Click the paper tab on the right edge to read. Drag it vertically to move it.
  Right-click for browser access, reconnect and quit.
- Click the arrow or press Esc to collapse the reader. Esc closes an open
  dialog first. The menu bar coffee cup also toggles the reader.
- Pass `--open` at launch to start expanded. Opening a publisher link uses the
  system browser. Downloads use the macOS save dialog.

## Preview scope

The app currently requires an installed Python interpreter and uses local ad-hoc
signing. It is a source build, with no bundled interpreter, notarized installer
or update channel. Test display changes, VoiceOver and keyboard navigation on
the intended Mac before distribution.
