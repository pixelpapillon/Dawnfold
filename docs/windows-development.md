# Dawnfold on Windows

Dawnfold's Windows host uses WinForms with WebView2. It runs the shared
local Python service and opens the same desktop paper as the Mac host.

## Build and run

Use Windows 10 1809 or later on x64, the .NET 10 SDK, Python 3.11 or later
and the Microsoft Edge WebView2 Runtime. Run the following from the checkout
in PowerShell 7.

```powershell
dotnet build .\desktop\PatchCue.Desktop.csproj -c Release
$qaRoot = Join-Path ([IO.Path]::GetTempPath()) ("Dawnfold-QA-" + [guid]::NewGuid())
$qaPort = 18765 # Pick an unused loopback port.
py -3 -B tests/windows/seed_reader.py $qaRoot
$qaDb = Join-Path $qaRoot 'news.sqlite3'
dotnet run --project .\desktop\PatchCue.Desktop.csproj -c Release -- --port $qaPort --news-db $qaDb
```

The seed command creates a fresh directory and a six-story synthetic edition.
Passing the database explicitly gives the new process its own WebView2
profile and first-launch marker beside the test database. The process opens
the paper on its first launch. Later launches start collapsed. Add `--open`
to force it open.

The packaged app includes Python and .NET. A release build can be staged
with `desktop/build.ps1` and Inno Setup 6. Use a separate `-KeyFile` and
`-Output` for test packages. The installer carries the existing product ID
and should be installed only on an approved test machine or test account.
A private test key verifies only that build's updater assets. It does not
give the installer a Windows Authenticode signature.

## Test record

See the captured [Windows screens](images/windows-qa/) for the edge tab,
Receipt, Editorial, first launch, project selection, optional model and
whole-edition review. They show a synthetic edition. The Chinese review
used a local mock provider.

The Windows setup harness uses its own product identity, paths and launch
stubs to verify upgrades and SQLite recovery. The staged application with
embedded Python was also launched separately in WebView2. For automated
layout checks, leave the synthetic reader running and execute
`node tests/windows-reader.cjs` with `playwright-core` available.
Set `DAWNFOLD_QA_ORIGIN` if using a different QA port. The script uses
Chromium for the 45 theme, text size and viewport combinations.
