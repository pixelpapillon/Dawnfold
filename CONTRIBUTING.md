# Contributing to Dawnfold

Dawnfold is an English personal newspaper. Keep the default edition readable
in about three minutes. Changes to the selector should explain which story
loses its place when a new one enters.

## Local checks

Use Python 3.11 or later. The runtime has no third-party Python dependencies.
Run the offline suite from the checkout.

```sh
python -m unittest discover -s tests -v
python evaluate.py
python integrations/skills/verify.py
```

For the Windows host use PowerShell 7 with .NET 10 and Inno Setup 6.

```powershell
dotnet build desktop/PatchCue.Desktop.csproj -c Release
./tests/windows/test_update_policy.ps1
./tests/windows/test_update_staging.ps1
./tests/windows/test_setup.ps1 -Iscc ISCC.exe -Python python.exe
```

The setup harness uses a temporary product identity and isolated folders.
Document skipped checks. Real-device tests should include keyboard access,
screen readers, offline recovery and upgrades from an older profile.

## Project boundaries

- The sidebar, CLI, MCP tool and handoff share the same editorial logic.
  Add reader surfaces around that contract. Keep private profile fields
  outside exported editions.
- The Python import root, legacy CLI alias, data directory and Windows AppId
  keep their historical names for compatibility. The public name is Dawnfold.
- Use synthetic fixtures and disposable folders. A real profile, backup,
  credential or assistant transcript should never appear in a patch or log.
- Include a failing example and a regression test for fixes. For performance
  changes, compare identical inputs and report the sample size and platform.
- Describe user-visible behavior, tests run and remaining limits in your pull
  request. Contributions are made under the [MIT License](LICENSE).
  Follow [SECURITY.md](SECURITY.md) for private vulnerability reports.
