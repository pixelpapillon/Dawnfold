#Requires -Version 5.1
<#
    Sandboxed checks for the per-user Dawnfold (formerly PatchCue News) Windows installer.

    Static contract checks always run. The build-isolation probe and the
    synthetic install/upgrade scenarios only write under the system temporary
    directory with test-only AppId/mutex values and redirected shell folders.
    When ISCC.exe (Inno Setup 6) and a host Python 3.11+ are available, the
    script compiles a baseline synthetic 0.2.0 installer (which still uses the
    legacy "PatchCue News" display label and shortcut names) and the current
    synthetic Dawnfold installer, installs 0.2.0 with /TASKS, seeds a real schema-1
    SQLite fixture, upgrades silently with no /TASKS (mirroring Updates.Install),
    and verifies that the upgrade replaces the legacy shortcuts with exactly one
    Dawnfold shortcut per chosen task, updates the Apps & features display
    identity, and that the installed package can list and restore the
    pre-install backup through Newsroom.restore_backup. One scenario keeps a
    live WAL connection open during setup to exercise the online SQLite backup.

    Nothing here launches the real Dawnfold installation, the real user
    database, the staged release or the real HKCU uninstall key.
#>
[CmdletBinding()]
param(
    [string]$Iscc,
    [string]$Python,
    [switch]$StaticOnly,
    [switch]$KeepSandbox
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$issues = Join-Path $root 'desktop\PatchCue.iss'
$buildScript = Join-Path $root 'desktop\build.ps1'
$program = Join-Path $root 'desktop\Program.cs'
$releasePolicy = Join-Path $root 'desktop\ReleasePolicy.cs'
$updatesPath = Join-Path $root 'desktop\Updates.cs'
$sidebar = Join-Path $root 'patchcue\sidebar.py'
$desktopWindow = Join-Path $root 'desktop\DesktopWindow.cs'
$receiptTab = Join-Path $root 'desktop\ReceiptTab.cs'
$localNews = Join-Path $root 'desktop\LocalNewsService.cs'
$updates = Join-Path $root 'desktop\Updates.cs'
$visibleIdentity = Join-Path $root 'desktop\VisibleIdentity.cs'
$desktopProject = Join-Path $root 'desktop\PatchCue.Desktop.csproj'

$script:Failures = New-Object 'System.Collections.Generic.List[string]'
$script:Passed = 0
$script:TestAppIds = New-Object 'System.Collections.Generic.List[string]'
$script:ActiveProcesses = New-Object 'System.Collections.Generic.List[System.Diagnostics.Process]'
$script:RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$script:PinnedPythonHash = '76F238F606250C87C6BEAC75DCCD35EE99070A13490555936ABB6CB64ECCE3D0'
$script:HostPython = $null

function Add-Result {
    param([bool]$Condition, [string]$Message)
    if ($Condition) {
        $script:Passed++
        Write-Host ('[PASS] ' + $Message)
    } else {
        $script:Failures.Add($Message)
        Write-Host ('[FAIL] ' + $Message)
    }
}

function Read-Text {
    param([string]$Path)
    return [System.IO.File]::ReadAllText($Path)
}

function Get-CSharpMethodBody {
    param([string]$Source, [int]$Index)
    if ($Index -lt 0 -or $Index -ge $Source.Length) { return $null }
    if ($Source.Length -ge ($Index + 2) -and $Source.Substring($Index, 2) -eq '=>') {
        $depth = 0
        $inString = $false
        $escape = $false
        for ($i = $Index + 2; $i -lt $Source.Length; $i++) {
            $c = $Source[$i]
            if ($inString) {
                if ($escape) { $escape = $false }
                elseif ($c -eq '\') { $escape = $true }
                elseif ($c -eq '"') { $inString = $false }
            } else {
                if ($c -eq '"') { $inString = $true }
                elseif ($c -eq '(') { $depth++ }
                elseif ($c -eq ')') { $depth-- }
                elseif ($c -eq ';' -and $depth -eq 0) {
                    return $Source.Substring($Index + 2, $i - $Index - 2)
                }
            }
        }
        return $null
    }
    if ($Source[$Index] -eq '{') {
        $depth = 0
        $inString = $false
        $escape = $false
        for ($i = $Index; $i -lt $Source.Length; $i++) {
            $c = $Source[$i]
            if ($inString) {
                if ($escape) { $escape = $false }
                elseif ($c -eq '\') { $escape = $true }
                elseif ($c -eq '"') { $inString = $false }
            } else {
                if ($c -eq '"') { $inString = $true }
                elseif ($c -eq '{') { $depth++ }
                elseif ($c -eq '}') {
                    $depth--
                    if ($depth -eq 0) {
                        return $Source.Substring($Index + 1, $i - $Index - 1)
                    }
                }
            }
        }
    }
    return $null
}

function ConvertTo-CanonicalVersionExpression {
    param([string]$Text, [string]$Parameter)
    $p = [regex]::Escape($Parameter)
    $result = $Text
    $result = [regex]::Replace($result, ('\{\s*' + $p + '\.Major\s*\}\.\{\s*' + $p + '\.Minor\s*\}\.\{\s*' + $p + '\.Build\s*\}'), '{<<VER3>>}')
    $result = [regex]::Replace($result, ($p + '\.Major\s*\+\s*"\."\s*\+\s*' + $p + '\.Minor\s*\+\s*"\."\s*\+\s*' + $p + '\.Build'), '<<VER3>>')
    $result = [regex]::Replace($result, ('\{\s*' + $p + '\.ToString\(\s*3(?:\s*,\s*[^{}]+)?\)\s*\}'), '{<<VER3>>}')
    $result = [regex]::Replace($result, ($p + '\.ToString\(\s*3(?:\s*,\s*[^)]+)?\)'), '<<VER3>>')
    return $result
}

function ConvertTo-FileNameShape {
    param([string]$Expression)
    $shape = [regex]::Replace($Expression, 'string\.Create\s*\([^,]+,\s*(?<inner>\$?"(?:\\.|[^"\\])*")\s*\)', '${inner}')
    $shape = [regex]::Replace($shape, 'FormattableString\.Invariant\s*\(\s*(?<inner>\$?"(?:\\.|[^"\\])*")\s*\)', '${inner}')
    $shape = [regex]::Replace($shape, '\breturn\b', '')
    $shape = [regex]::Replace($shape, '[\s+$\{\};"]', '')
    return $shape
}

function Get-ReleaseFileNameTemplate {
    param([string]$Source)
    $signature = [regex]::Match($Source, '\bstatic\s+string\s+FileName\s*\(\s*(?:System\.)?Version\s+(?<param>[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*')
    if (-not $signature.Success) { return $null }
    $parameter = $signature.Groups['param'].Value
    $body = Get-CSharpMethodBody -Source $Source -Index ($signature.Index + $signature.Length)
    if ($null -eq $body) { return $null }

    $constants = @{}
    foreach ($match in [regex]::Matches($Source, '\bconst\s+string\s+(?<name>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*"(?<value>(?:\\.|[^"\\])*)"\s*;')) {
        $constants[$match.Groups['name'].Value] = [regex]::Replace($match.Groups['value'].Value, '\\(.)', '$1')
    }
    foreach ($name in $constants.Keys) {
        $body = [regex]::Replace($body, '\b' + [regex]::Escape($name) + '\b', $constants[$name])
    }

    $helpers = @{}
    foreach ($match in [regex]::Matches($Source, '\bstatic\s+string\s+(?<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(\s*(?:System\.)?Version\s+(?<param>[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*')) {
        $helperName = $match.Groups['name'].Value
        if ($helperName -eq 'FileName') { continue }
        $helperParameter = $match.Groups['param'].Value
        $helperBody = Get-CSharpMethodBody -Source $Source -Index ($match.Index + $match.Length)
        if ($null -eq $helperBody) { continue }
        foreach ($constantName in $constants.Keys) {
            $helperBody = [regex]::Replace($helperBody, '\b' + [regex]::Escape($constantName) + '\b', $constants[$constantName])
        }
        $helperBody = ConvertTo-CanonicalVersionExpression -Text $helperBody -Parameter $helperParameter
        $returnMatch = [regex]::Match($helperBody, '(?s)\breturn\s+(?<expr>[^;]+);')
        $helperExpression = if ($returnMatch.Success) { $returnMatch.Groups['expr'].Value } else { $helperBody }
        if ((ConvertTo-FileNameShape -Expression $helperExpression) -ceq '<<VER3>>') {
            $helpers[$helperName] = $true
        }
    }
    foreach ($helperName in $helpers.Keys) {
        $body = [regex]::Replace($body, ('\b' + [regex]::Escape($helperName) + '\s*\(\s*' + [regex]::Escape($parameter) + '\s*\)'), '<<VER3>>')
    }

    $body = ConvertTo-CanonicalVersionExpression -Text $body -Parameter $parameter

    foreach ($match in [regex]::Matches($body, '\b(?:var|string)\s+(?<name>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?<expr>[^;]+);')) {
        $localName = $match.Groups['name'].Value
        $localShape = ConvertTo-FileNameShape -Expression $match.Groups['expr'].Value
        if ($localShape.Contains('<<VER3>>')) {
            $body = [regex]::Replace($body, '\b' + [regex]::Escape($localName) + '\b', $localShape)
        }
    }

    $returnMatch = [regex]::Match($body, '(?s)\breturn\s+(?<expr>[^;]+);')
    $expression = if ($returnMatch.Success) { $returnMatch.Groups['expr'].Value } else { $body }
    return (ConvertTo-FileNameShape -Expression $expression)
}

function Find-Iscc {
    param([string]$Requested)
    if ($Requested) {
        if (-not (Test-Path -LiteralPath $Requested)) { throw "ISCC.exe was not found at $Requested" }
        return (Resolve-Path -LiteralPath $Requested).Path
    }
    $command = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $candidates = @()
    $pf86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    if ($pf86) { $candidates += (Join-Path (Join-Path $pf86 'Inno Setup 6') 'ISCC.exe') }
    if ($env:ProgramFiles) { $candidates += (Join-Path (Join-Path $env:ProgramFiles 'Inno Setup 6') 'ISCC.exe') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path (Join-Path (Join-Path $env:LOCALAPPDATA 'Programs') 'Inno Setup 6') 'ISCC.exe') }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Find-Python {
    param([string]$Requested)
    if ($Requested) {
        if (-not (Test-Path -LiteralPath $Requested)) { throw "Python was not found at $Requested" }
        return (Resolve-Path -LiteralPath $Requested).Path
    }
    foreach ($name in @('python.exe', 'python')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) { return $command.Source }
    }
    $launcher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if (-not $launcher) { $launcher = Get-Command 'py' -ErrorAction SilentlyContinue }
    if ($launcher) {
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $launcherPath = $launcher.Source
            $resolved = & $launcherPath -3 -c "import sys; print(sys.executable)" 2>$null
            $code = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previous
        }
        if ($code -eq 0 -and $resolved) {
            $path = ([string]($resolved | Select-Object -First 1)).Trim()
            if ($path -and (Test-Path -LiteralPath $path)) { return $path }
        }
    }
    return $null
}

function Test-HostPython {
    param([string]$Path)
    if (-not $Path) { return $false }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Path -I -c "import sqlite3, sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
        $code = $LASTEXITCODE
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { return $false }
    $number = 0
    if (-not [int]::TryParse(([string]($output | Select-Object -First 1)).Trim(), [ref]$number)) { return $false }
    return ($number -ge 311)
}

function Quote-Argument {
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    if ($Value.Length -eq 0) { return '""' }
    if ($Value -match '[\s"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}

function Invoke-Iscc {
    param([string]$Compiler, [string]$Script, [hashtable]$Defines)
    $arguments = @()
    foreach ($key in ($Defines.Keys | Sort-Object)) {
        $arguments += ('/D{0}={1}' -f $key, $Defines[$key])
    }
    $arguments += $Script
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Compiler @arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) {
        $text = ($output | ForEach-Object { $_.ToString() }) -join "`n"
        throw ("ISCC failed with exit code {0}:`n{1}" -f $code, $text)
    }
}

function Invoke-HostPython {
    param([string]$ScriptPath, [string[]]$Arguments)
    if (-not $script:HostPython) { throw 'Host Python 3.11+ is required for this synthetic check.' }
    $all = @('-I', '-B', $ScriptPath) + $Arguments
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $script:HostPython @all 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    $text = ($output | ForEach-Object { $_.ToString() }) -join "`n"
    if ($code -ne 0) {
        throw ("Host Python helper failed (exit {0}): {1}" -f $code, $text)
    }
    return $text
}

function New-Stage {
    param([string]$Path, [string]$Marker, [switch]$RealPackage)
    $pythonDir = Join-Path $Path 'python'
    $licensesDir = Join-Path $Path 'licenses'
    New-Item -ItemType Directory -Force -Path $Path,$pythonDir,$licensesDir | Out-Null
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $Path 'PatchCue.Desktop.exe'), $Marker, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $Path 'version.txt'), $Marker, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $pythonDir 'python.exe'), $Marker, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $licensesDir 'README.txt'), $Marker, $utf8)
    $packageDir = Join-Path $Path 'patchcue'
    if ($RealPackage) {
        Copy-Item -LiteralPath (Join-Path $root 'patchcue') -Destination $Path -Recurse -Force
        Get-ChildItem -LiteralPath $packageDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | Remove-Item -Force
        if (-not (Test-Path -LiteralPath (Join-Path $packageDir 'sidebar.py'))) {
            throw 'The synthetic stage did not receive the real patchcue package.'
        }
    } else {
        $panelDir = Join-Path $packageDir 'panel'
        New-Item -ItemType Directory -Force -Path $panelDir | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $panelDir 'index.html'), $Marker, $utf8)
    }
}

function New-SandboxScript {
    param(
        [string]$Source,
        [string]$Destination,
        [string]$AppId,
        [string]$ProgramsDir,
        [string]$DataDir,
        [string]$ProgramsMenuDir,
        [string]$DesktopDir,
        [string]$StartupDir,
        [switch]$Baseline
    )
    if (-not $script:HostPython) { throw 'Host Python path is required to build a sandbox script.' }
    $text = Read-Text $Source
    if ($Baseline) {
        # Represent the previously shipped 0.2.0 installer's visible identity:
        # "PatchCue News" shortcuts and display labels, no Dawnfold metadata and
        # no legacy-shortcut cleanup. The later Baseline block also removes the
        # 0.2.1 pre-install backup and mutex-quiescence additions.
        $text = $text.Replace('AppName=Dawnfold', 'AppName=PatchCue News')
        $text = $text.Replace('AppPublisher=Dawnfold', 'AppPublisher=PatchCue')
        $text = $text.Replace('DefaultGroupName=Dawnfold', 'DefaultGroupName=PatchCue')
        $text = [regex]::Replace($text, '(?m)^AppComments=[^\r\n]*\r?\n?', '')
        $text = $text.Replace('Description: "Open Dawnfold when I sign in"', 'Description: "Open PatchCue when I sign in"')
        $text = $text.Replace('Description: "Open Dawnfold"', 'Description: "Open PatchCue News"')
        $text = $text.Replace('Name: "{userprograms}\Dawnfold"', 'Name: "{userprograms}\PatchCue News"')
        $text = $text.Replace('Name: "{userdesktop}\Dawnfold"', 'Name: "{userdesktop}\PatchCue News"')
        $text = $text.Replace('Name: "{userstartup}\Dawnfold"', 'Name: "{userstartup}\PatchCue News"')
        $text = [regex]::Replace($text, '(?ms)^\[InstallDelete\][ \t]*\r?\n.*?(?=^\[)', '')
    }
    $text = $text.Replace('{localappdata}\Programs\PatchCue', $ProgramsDir)
    $text = $text.Replace('{localappdata}\PatchCue', $DataDir)
    $text = $text.Replace('{userprograms}', $ProgramsMenuDir)
    $text = $text.Replace('{userdesktop}', $DesktopDir)
    $text = $text.Replace('{userstartup}', $StartupDir)
    $text = [regex]::Replace($text, '(?m)^AppId=PatchCue\.News[ \t\r]*$', ('AppId=' + $AppId))
    $text = [regex]::Replace($text, '(?m)^AppMutex=Local\\PatchCue\.News\.8765[ \t\r]*$', ('AppMutex=Local\' + $AppId))
    $text = [regex]::Replace($text, '(?m)^SetupMutex=PatchCue\.Setup[ \t\r]*$', ('SetupMutex=' + $AppId + '.Setup'))
    $mutexConstReplacement = '$1' + "'Local\$AppId'"
    $text = [regex]::Replace($text, "(?m)^([ \t]*AppMutexName = )'Local\\PatchCue\.News\.8765'", $mutexConstReplacement)
    if ($script:HostPython.Contains("'")) { throw "The host Python path cannot be embedded in a Pascal string: $($script:HostPython)" }
    $text = $text.Replace("ExpandConstant('{app}\python\python.exe')", ("'" + $script:HostPython + "'"))
    # The synthetic stage has no real WebView2 bootstrapper or launchable app.
    $text = [regex]::Replace($text, '(?m)^Source: "\{#Bootstrapper\}";[^\r\n]*\r?\n?', "; sandbox: WebView2 bootstrapper line omitted`r`n")
    $text = [regex]::Replace($text, '(?m)^Filename: "\{tmp\}\\MicrosoftEdgeWebview2Setup\.exe";[^\r\n]*\r?\n?', "; sandbox: WebView2 bootstrapper run omitted`r`n")
    $text = [regex]::Replace($text, '(?m)^Filename: "\{app\}\\PatchCue\.Desktop\.exe"; Description:[^\r\n]*\r?\n?', "; sandbox: synthetic app launch omitted`r`n")
    if ($Baseline) {
        # Represent the previously shipped 0.2.0 installer: no new pre-install
        # backup hook, no PrepareToInstall mutex wait, and no explicit carry-over
        # directives (Inno Setup defaults remain in effect).
        $text = $text.Substring($text.IndexOf('[Setup]'))
        $text = $text.Replace('{#InstallerBaseName}', 'PatchCue-Setup-{#Version}-x64')
        $text = [regex]::Replace($text, '(?m)^VersionInfo(?:Product)?Version=\{[^\r\n]*\r?\n', '')
        $text = [regex]::Replace($text, '(?m)^UsePreviousAppDir=yes[ \t\r]*\r?\n', '')
        $text = [regex]::Replace($text, '(?m)^UsePreviousTasks=yes[ \t\r]*\r?\n', '')
        $codeReplacement = '[Code]' + "`r`n`r`n" + '$1'
        $text = [regex]::Replace($text, '(?s)\[Code\][ \t]*\r?\n.*?(function NeedsWebView: Boolean;)', $codeReplacement)
    }
    if ($text -match '\{localappdata\}|\{userdesktop\}|\{userstartup\}|\{userprograms\}') {
        throw 'The sandbox script still contains a real profile constant.'
    }
    if ($text -match 'Local\\PatchCue\.News\.8765') {
        throw 'The sandbox script still contains the real app mutex.'
    }
    if ($text -match '(?m)^AppId=PatchCue\.News[ \t\r]*$') {
        throw 'The sandbox script still contains the real AppId.'
    }
    if ($text -match '(?m)^SetupMutex=PatchCue\.Setup[ \t\r]*$') {
        throw 'The sandbox script still contains the real setup mutex.'
    }
    if ($text.Contains("ExpandConstant('{app}\python\python.exe')")) {
        throw 'The sandbox script still points at the bundled host Python path.'
    }
    if ($Baseline -and $text -match 'Dawnfold|InstallDelete|AppComments|backup\.backup|ssPostInstall|PrepareToInstall') {
        throw 'The baseline sandbox script still contains Dawnfold rebrand or new backup or quiescence code.'
    }
    $utf8Bom = New-Object System.Text.UTF8Encoding($true)
    [System.IO.File]::WriteAllText($Destination, $text, $utf8Bom)
}

function Invoke-SetupProcess {
    param([string]$FilePath, [string[]]$Arguments, [int]$TimeoutSeconds = 240)
    $argLine = ''
    if ($Arguments -and $Arguments.Count -gt 0) {
        $argLine = ($Arguments | ForEach-Object { Quote-Argument $_ }) -join ' '
    }
    $parameters = @{ FilePath = $FilePath; PassThru = $true }
    if ($argLine) { $parameters['ArgumentList'] = $argLine }
    $process = Start-Process @parameters
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        try { $process.Kill() } catch { }
        throw ("Setup process timed out after {0}s: {1}" -f $TimeoutSeconds, $FilePath)
    }
    $process.Refresh()
    return $process.ExitCode
}

function Get-ShortcutTarget {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    return ([string]($shortcut.TargetPath))
}

function Get-UninstallEntry {
    param([string]$AppId)
    foreach ($registryRoot in @(
            'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\',
            'HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\')) {
        $key = $registryRoot + $AppId + '_is1'
        if (Test-Path -LiteralPath $key) { return (Get-ItemProperty -LiteralPath $key) }
    }
    return $null
}

function Get-EntryString {
    param($Entry, [string]$Name)
    if ($null -eq $Entry) { return '' }
    $property = $Entry.PSObject.Properties[$Name]
    if ($null -eq $property -or $null -eq $property.Value) { return '' }
    return [string]$property.Value
}

function Test-Shortcut {
    param([string]$Name, [string]$ShortcutPath, [bool]$Expected, [string]$ExpectedTarget)
    $exists = Test-Path -LiteralPath $ShortcutPath
    if ($Expected) {
        Add-Result ($exists -eq $true) ("[{0}] shortcut exists: {1}" -f $Name, (Split-Path $ShortcutPath -Leaf))
        if ($exists) {
            $target = Get-ShortcutTarget -Path $ShortcutPath
            if ($null -eq $target) { $target = '' }
            $same = [string]::Equals($target, $ExpectedTarget, [System.StringComparison]::OrdinalIgnoreCase)
            Add-Result $same ("[{0}] shortcut targets the expected app: {1}" -f $Name, (Split-Path $ShortcutPath -Leaf))
        }
    } else {
        Add-Result (-not $exists) ("[{0}] shortcut stays absent: {1}" -f $Name, (Split-Path $ShortcutPath -Leaf))
    }
}

function Test-BuildIsolationProbe {
    param([string]$SandboxRoot)
    $probeRoot = Join-Path $SandboxRoot 'build-isolation'
    $probeTools = Join-Path $probeRoot 'tools'
    $probeKey = Join-Path $probeRoot 'signing\release-key.dpapi'
    $probeOutput = Join-Path $probeRoot 'dist'
    $probeAssets = Join-Path $probeRoot 'obj\project.assets.json'
    $probePackage = Join-Path $probeRoot 'nuget\microsoft.web.webview2\1.0.3800.47'
    $probeTemp = Join-Path $probeRoot 'tmp'
    New-Item -ItemType Directory -Force -Path $probeRoot | Out-Null
    $distPath = Join-Path $root 'dist'
    $hadDist = Test-Path -LiteralPath $distPath
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $buildScript -Offline -Tools $probeTools -KeyFile $probeKey -Output $probeOutput -Assets $probeAssets -WebViewPackage $probePackage -TempRoot $probeTemp 2>&1
        $failed = $false
    } catch {
        $failed = $true
        $output = @($_.Exception.Message)
    } finally {
        $ErrorActionPreference = $previous
    }
    $text = ($output | ForEach-Object { $_.ToString() }) -join "`n"
    Add-Result (($failed -and ($text -match 'Offline prerequisite missing'))) 'desktop/build.ps1 -Offline with explicit sandbox paths fails fast with the missing prerequisite message'
    Add-Result (-not (Test-Path -LiteralPath $probeKey)) 'build isolation probe did not create or read a release key outside the sandbox'
    Add-Result (-not (Test-Path -LiteralPath $probeOutput)) 'build isolation probe did not create the sandbox output before prerequisite validation'
    Add-Result ((Test-Path -LiteralPath $distPath) -eq $hadDist) 'build isolation probe did not create the repository dist directory'
    Write-Host ('  Build isolation probe output: ' + ($text -replace "`r?`n", ' | '))
}

$fixtureCode = @'
import json
import sqlite3
import sys
import time
from pathlib import Path

NEWS_DB_ID = 1346588238


def create(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("PRAGMA application_id = %d" % NEWS_DB_ID)
        conn.execute("PRAGMA user_version = 1")
        conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
        now = int(time.time())
        story = {
            "id": "0000000000000000000000a1",
            "title": "Synthetic lunar observatory",
            "url": "https://example.invalid/lunar",
            "summary": "Synthetic summary for migration.",
            "at": now - 900,
            "topics": ["science"],
            "kind": "article",
            "source": "bbc",
        }
        saved = dict(story)
        saved["savedAt"] = now - 300
        prefs = {
            "topics": ["science"],
            "muted": ["world"],
            "explore": 2,
            "sources": ["bbc"],
            "keywords": ["Lunar"],
        }
        rows = {
            "prefs": prefs,
            "cache": {"bbc": {"stories": [story], "at": now - 600, "status": "ok", "retryAt": 0}},
            "saved": {story["id"]: saved},
            "note": "pre-upgrade private note",
            "connections": [],
        }
        conn.executemany(
            "INSERT INTO news_state(key, value) VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in rows.items()],
        )
    conn.close()


def hold(path, ready, release):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO news_state(key, value) VALUES (?, ?)",
            ("wal_only", json.dumps("committed only to the live WAL")),
        )
    Path(ready).write_text("ready", encoding="utf-8")
    deadline = time.time() + 180
    while not Path(release).exists() and time.time() < deadline:
        time.sleep(0.1)
    conn.close()


if len(sys.argv) < 3:
    raise SystemExit("usage: fixture.py create|hold <db> [ready release]")
mode = sys.argv[1]
database = Path(sys.argv[2])
if mode == "create":
    create(database)
elif mode == "hold":
    if len(sys.argv) < 5:
        raise SystemExit("usage: fixture.py hold <db> <ready> <release>")
    if not database.exists():
        create(database)
    hold(database, sys.argv[3], sys.argv[4])
else:
    raise SystemExit("unknown fixture mode")
'@

$verifyCode = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

app_dir = Path(sys.argv[1])
database = Path(sys.argv[2])
expect_wal = sys.argv[3] == "1"
sys.path.insert(0, str(app_dir))

from patchcue.sidebar import NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom

story_id = "0000000000000000000000a1"
backup_dir = database.parent / "backups"
names = sorted(p.name for p in backup_dir.glob("before-install-*.sqlite3"))
if len(names) != 1:
    raise SystemExit("expected exactly one before-install backup, found %d" % len(names))
name = names[0]
backup_path = backup_dir / name
with closing(sqlite3.connect(backup_path)) as conn:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    application_id = conn.execute("PRAGMA application_id").fetchone()[0]
    library = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'news_library'"
    ).fetchone()
    stored = {key: json.loads(value) for key, value in conn.execute("SELECT key, value FROM news_state")}
if version != NEWS_SCHEMA_VERSION:
    raise SystemExit("backup schema version %r is not %r" % (version, NEWS_SCHEMA_VERSION))
if application_id != NEWS_DB_ID:
    raise SystemExit("backup application id does not match")
if library is None:
    raise SystemExit("backup is missing news_library")
if stored.get("note") != "pre-upgrade private note":
    raise SystemExit("backup lost the private note")
if stored.get("prefs", {}).get("explore") != 2:
    raise SystemExit("backup lost preferences")
if story_id not in stored.get("saved", {}):
    raise SystemExit("backup lost the saved story")
if expect_wal and stored.get("wal_only") != "committed only to the live WAL":
    raise SystemExit("online backup missed the committed WAL row")
if (not expect_wal) and "wal_only" in stored:
    raise SystemExit("unexpected WAL row in a non-WAL fixture")
if expect_wal:
    with closing(sqlite3.connect(database)) as conn:
        live_version = conn.execute("PRAGMA user_version").fetchone()[0]
        live = {key: json.loads(value) for key, value in conn.execute("SELECT key, value FROM news_state")}
    if live_version != 1:
        raise SystemExit("setup changed the live WAL database schema before the app migrated it")
    if (live.get("note") != "pre-upgrade private note"
            or live.get("wal_only") != "committed only to the live WAL"
            or live.get("prefs", {}).get("explore") != 2
            or story_id not in live.get("saved", {})):
        raise SystemExit("setup changed live WAL database rows")

room = Newsroom(database)
listed = {item["name"] for item in room.backups()}
if name not in listed:
    raise SystemExit("backup is not listed by Newsroom.backups()")
restored = room.restore_backup(name)
if restored.get("note") != "pre-upgrade private note":
    raise SystemExit("restored note is missing")
if restored.get("prefs", {}).get("topics") != ["science"] or restored["prefs"].get("muted") != ["world"]:
    raise SystemExit("restored preferences differ")
if restored.get("prefs", {}).get("explore") != 2:
    raise SystemExit("restored explore level differs")
saved = restored.get("saved", [])
if not any(isinstance(item, dict) and item.get("id") == story_id and item.get("title") == "Synthetic lunar observatory" for item in saved):
    raise SystemExit("restored saved story is missing")
if expect_wal and room.read().get("wal_only") != "committed only to the live WAL":
    raise SystemExit("restored WAL row is missing")
matches = room.search({"query": "observatory", "days": 7})["results"]
if not any(item["id"] == story_id for item in matches):
    raise SystemExit("migrated archive story is missing from the restored database")
print("verified " + name + " (schema " + str(version) + ")")
'@

function Test-MigrationScenario {
    param(
        [string]$Name,
        [string]$OldTasks,
        [bool]$ExpectDesktop,
        [bool]$ExpectStartup,
        [string]$CustomDir,
        [bool]$LiveWal,
        [bool]$SeedLegacyShortcuts,
        [string]$Compiler,
        [string]$Sandbox
    )
    Write-Host ''
    Write-Host ("Scenario: {0} (old /TASKS: '{1}', custom dir: '{2}', live WAL: {3}, seed legacy shortcuts: {4})" -f $Name, $OldTasks, $CustomDir, $LiveWal, $SeedLegacyShortcuts)
    $scenarioRoot = Join-Path $Sandbox ("scenario-" + $Name)
    $dataDir = Join-Path $scenarioRoot 'data'
    $defaultProgramsDir = Join-Path (Join-Path $scenarioRoot 'Programs') 'PatchCue'
    $programsDir = if ($CustomDir) { $CustomDir } else { $defaultProgramsDir }
    $programsMenuDir = Join-Path $scenarioRoot 'ProgramsMenu'
    $desktopDir = Join-Path $scenarioRoot 'Desktop'
    $startupDir = Join-Path $scenarioRoot 'Startup'
    $oldStage = Join-Path $scenarioRoot 'old-stage'
    $newStage = Join-Path $scenarioRoot 'new-stage'
    $oldOutput = Join-Path $scenarioRoot 'out-old'
    $newOutput = Join-Path $scenarioRoot 'out-new'
    New-Item -ItemType Directory -Force -Path $dataDir,$programsMenuDir,$desktopDir,$startupDir,$oldOutput,$newOutput | Out-Null
    New-Stage -Path $oldStage -Marker 'synthetic-old-build-0.2.0'
    $newMarker = "synthetic-new-build-$script:DesktopVersion"
    New-Stage -Path $newStage -Marker $newMarker -RealPackage

    $safeName = $Name -replace '[^A-Za-z0-9]', ''
    $appId = 'PatchCue.SetupTest.' + $safeName + '.' + $script:RunId
    $script:TestAppIds.Add($appId)
    $layout = @{
        AppId = $appId
        ProgramsDir = $defaultProgramsDir
        DataDir = $dataDir
        ProgramsMenuDir = $programsMenuDir
        DesktopDir = $desktopDir
        StartupDir = $startupDir
    }
    $oldScript = Join-Path $scenarioRoot 'old.iss'
    $newScript = Join-Path $scenarioRoot 'new.iss'
    $oldLayout = @{ Source = $issues; Destination = $oldScript; Baseline = $true }
    $newLayout = @{ Source = $issues; Destination = $newScript }
    foreach ($key in $layout.Keys) {
        $oldLayout[$key] = $layout[$key]
        $newLayout[$key] = $layout[$key]
    }
    New-SandboxScript @oldLayout
    New-SandboxScript @newLayout
    $bootstrapper = Join-Path $scenarioRoot 'synthetic-webview.exe'
    [System.IO.File]::WriteAllText($bootstrapper, 'synthetic bootstrapper placeholder')

    $oldInstaller = Join-Path $oldOutput 'PatchCue-Setup-0.2.0-x64.exe'
    $newInstaller = Join-Path $newOutput ("Dawnfold-Setup-{0}-x64.exe" -f $script:DesktopVersion)
    Invoke-Iscc -Compiler $Compiler -Script $oldScript -Defines @{
        Version = '0.2.0'; Stage = $oldStage; Bootstrapper = $bootstrapper; Output = $oldOutput
    }
    Invoke-Iscc -Compiler $Compiler -Script $newScript -Defines @{
        Version = $script:DesktopVersion; Stage = $newStage; Bootstrapper = $bootstrapper; Output = $newOutput
    }
    Add-Result ((Test-Path -LiteralPath $oldInstaller) -and (Test-Path -LiteralPath $newInstaller)) ("[{0}] ISCC produced synthetic baseline 0.2.0 and current {1} installers" -f $Name, $script:DesktopVersion)
    if (-not ((Test-Path -LiteralPath $oldInstaller) -and (Test-Path -LiteralPath $newInstaller))) { return }
    $oldInfo = (Get-Item -LiteralPath $oldInstaller).VersionInfo
    $newInfo = (Get-Item -LiteralPath $newInstaller).VersionInfo
    Add-Result ($oldInfo.ProductName.TrimEnd() -eq 'PatchCue News') ("[{0}] baseline installer version info keeps the old PatchCue News product name (got '{1}')" -f $Name, $oldInfo.ProductName)
    Add-Result ($newInfo.ProductName.TrimEnd() -eq 'Dawnfold') ("[{0}] current installer ProductName is Dawnfold (got '{1}')" -f $Name, $newInfo.ProductName)
    Add-Result ($newInfo.FileDescription.TrimEnd() -eq 'Dawnfold Setup') ("[{0}] current installer FileDescription is Dawnfold Setup (got '{1}')" -f $Name, $newInfo.FileDescription)
    Add-Result ($newInfo.CompanyName.TrimEnd() -eq 'Dawnfold') ("[{0}] current installer CompanyName is Dawnfold (got '{1}')" -f $Name, $newInfo.CompanyName)

    $oldArguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
    if ($OldTasks) { $oldArguments += ('/TASKS=' + $OldTasks) }
    if ($CustomDir) { $oldArguments += ('/DIR=' + $CustomDir) }
    $oldCode = Invoke-SetupProcess -FilePath $oldInstaller -Arguments $oldArguments
    Add-Result ($oldCode -eq 0) ("[{0}] synthetic 0.2.0 installer exits 0 (got {1})" -f $Name, $oldCode)

    $exePath = Join-Path $programsDir 'PatchCue.Desktop.exe'
    $defaultExePath = Join-Path $defaultProgramsDir 'PatchCue.Desktop.exe'
    $versionPath = Join-Path $programsDir 'version.txt'
    $legacyDesktopLink = Join-Path $desktopDir 'PatchCue News.lnk'
    $legacyStartupLink = Join-Path $startupDir 'PatchCue News.lnk'
    $legacyMenuLink = Join-Path $programsMenuDir 'PatchCue News.lnk'
    $desktopLink = Join-Path $desktopDir 'Dawnfold.lnk'
    $startupLink = Join-Path $startupDir 'Dawnfold.lnk'
    $menuLink = Join-Path $programsMenuDir 'Dawnfold.lnk'
    $installedOld = if (Test-Path -LiteralPath $exePath) { Read-Text $exePath } else { '' }
    Add-Result ($installedOld -eq 'synthetic-old-build-0.2.0') ("[{0}] old build is installed only at the expected sandbox directory" -f $Name)
    if ($CustomDir) {
        Add-Result (-not (Test-Path -LiteralPath $defaultExePath)) ("[{0}] custom /DIR install did not use the default sandbox directory" -f $Name)
    }
    $legacyTarget = [System.IO.Path]::GetFullPath($exePath)
    $oldEntry = Get-UninstallEntry -AppId $appId
    $oldDisplayName = Get-EntryString -Entry $oldEntry -Name 'DisplayName'
    Add-Result ($oldDisplayName -match '^PatchCue News( |$)') ("[{0}] baseline 0.2.0 registers the legacy PatchCue News display name (got '{1}')" -f $Name, $oldDisplayName)
    Add-Result (-not (Test-Path -LiteralPath $desktopLink) -and -not (Test-Path -LiteralPath $startupLink) -and -not (Test-Path -LiteralPath $menuLink)) ("[{0}] baseline 0.2.0 creates no Dawnfold-branded shortcuts" -f $Name)
    Test-Shortcut -Name ($Name + ' legacy') -ShortcutPath $legacyDesktopLink -Expected $ExpectDesktop -ExpectedTarget $legacyTarget
    Test-Shortcut -Name ($Name + ' legacy') -ShortcutPath $legacyStartupLink -Expected $ExpectStartup -ExpectedTarget $legacyTarget
    Test-Shortcut -Name ($Name + ' legacy') -ShortcutPath $legacyMenuLink -Expected $true -ExpectedTarget $legacyTarget

    if ($SeedLegacyShortcuts) {
        # Simulate legacy-named leftovers even though 0.2.0 had no desktop/startup task checked.
        $utf8Seed = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($legacyDesktopLink, 'stale legacy desktop shortcut placeholder', $utf8Seed)
        [System.IO.File]::WriteAllText($legacyStartupLink, 'stale legacy startup shortcut placeholder', $utf8Seed)
        Add-Result ((Test-Path -LiteralPath $legacyDesktopLink) -and (Test-Path -LiteralPath $legacyStartupLink)) ("[{0}] seeded stale legacy desktop/startup shortcut files before the upgrade" -f $Name)
    }

    $dbPath = Join-Path $dataDir 'news.sqlite3'
    $backupsDir = Join-Path $dataDir 'backups'
    New-Item -ItemType Directory -Force -Path $backupsDir | Out-Null
    $fixtureScript = Join-Path $scenarioRoot 'fixture.py'
    $verifyScript = Join-Path $scenarioRoot 'verify_restore.py'
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($fixtureScript, $fixtureCode, $utf8NoBom)
    [System.IO.File]::WriteAllText($verifyScript, $verifyCode, $utf8NoBom)
    $existingBackup = Join-Path $backupsDir 'PatchCue-20261227-010203-000000.sqlite3'
    $holder = $null
    try {
        $null = Invoke-HostPython -ScriptPath $fixtureScript -Arguments @('create', $dbPath)
        Copy-Item -LiteralPath $dbPath -Destination $existingBackup
        $existingHash = (Get-FileHash -LiteralPath $existingBackup -Algorithm SHA256).Hash
        $dbHash = ''
        if ($LiveWal) {
            $readyFile = Join-Path $scenarioRoot 'wal.ready'
            $releaseFile = Join-Path $scenarioRoot 'wal.release'
            $holderArgs = @('-I', '-B', $fixtureScript, 'hold', $dbPath, $readyFile, $releaseFile)
            $holderArgLine = ($holderArgs | ForEach-Object { Quote-Argument $_ }) -join ' '
            $holder = Start-Process -FilePath $script:HostPython -ArgumentList $holderArgLine -PassThru -WindowStyle Hidden
            $script:ActiveProcesses.Add($holder)
            $waitStarted = Get-Date
            while (-not (Test-Path -LiteralPath $readyFile)) {
                if ($holder.HasExited) { throw ("WAL fixture holder exited early with code {0}" -f $holder.ExitCode) }
                if (((Get-Date) - $waitStarted).TotalSeconds -gt 20) { throw 'WAL fixture holder did not become ready.' }
                Start-Sleep -Milliseconds 100
            }
        } else {
            $dbHash = (Get-FileHash -LiteralPath $dbPath -Algorithm SHA256).Hash
        }

        # Mirror Updates.Install: silent, no /TASKS, no /DIR, no interactive wizard.
        $newCode = Invoke-SetupProcess -FilePath $newInstaller -Arguments @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
        Add-Result ($newCode -eq 0) ("[{0}] synthetic {2} upgrade exits 0 (got {1})" -f $Name, $newCode, $script:DesktopVersion)

        if ($holder) {
            Set-Content -LiteralPath $releaseFile -Value 'release'
            if (-not $holder.WaitForExit(15000)) {
                try { $holder.Kill() } catch { }
                Add-Result $false ("[{0}] WAL fixture holder did not exit cleanly" -f $Name)
            } else {
                Add-Result ($holder.ExitCode -eq 0) ("[{0}] WAL fixture holder closed cleanly (code {1})" -f $Name, $holder.ExitCode)
            }
            $holder = $null
        }

        $installedNew = if (Test-Path -LiteralPath $exePath) { Read-Text $exePath } else { '' }
        $installedVersion = if (Test-Path -LiteralPath $versionPath) { Read-Text $versionPath } else { '' }
        Add-Result ($installedNew -eq $newMarker) ("[{0}] New app files replace the old build at the expected directory" -f $Name)
        Add-Result ($installedVersion -eq $newMarker) ("[{0}] version marker matches the new build after the upgrade" -f $Name)
        if ($CustomDir) {
            Add-Result (-not (Test-Path -LiteralPath $defaultExePath)) ("[{0}] silent upgrade kept the custom install directory" -f $Name)
        }

        $newEntry = Get-UninstallEntry -AppId $appId
        $newDisplayName = Get-EntryString -Entry $newEntry -Name 'DisplayName'
        Add-Result ($newDisplayName -match '^Dawnfold( |$)' -and $newDisplayName -notmatch 'PatchCue') ("[{0}] upgraded Add/Remove Programs display name is Dawnfold (got '{1}')" -f $Name, $newDisplayName)
        Add-Result ((Get-EntryString -Entry $newEntry -Name 'Publisher') -eq 'Dawnfold') ("[{0}] upgraded Add/Remove Programs publisher is Dawnfold (got '{1}')" -f $Name, (Get-EntryString -Entry $newEntry -Name 'Publisher'))
        Add-Result ((Get-EntryString -Entry $newEntry -Name 'Comments') -eq 'A personal newspaper') ("[{0}] upgraded Add/Remove Programs comments show the A personal newspaper tagline (got '{1}')" -f $Name, (Get-EntryString -Entry $newEntry -Name 'Comments'))

        $expectedTarget = [System.IO.Path]::GetFullPath($exePath)
        Add-Result (-not (Test-Path -LiteralPath $legacyDesktopLink) -and -not (Test-Path -LiteralPath $legacyStartupLink) -and -not (Test-Path -LiteralPath $legacyMenuLink)) ("[{0}] upgrade removes every legacy PatchCue News shortcut" -f $Name)
        Test-Shortcut -Name $Name -ShortcutPath $desktopLink -Expected $ExpectDesktop -ExpectedTarget $expectedTarget
        Test-Shortcut -Name $Name -ShortcutPath $startupLink -Expected $ExpectStartup -ExpectedTarget $expectedTarget
        Test-Shortcut -Name $Name -ShortcutPath $menuLink -Expected $true -ExpectedTarget $expectedTarget
        $desktopLinks = @(Get-ChildItem -LiteralPath $desktopDir -Filter '*.lnk' -File -ErrorAction SilentlyContinue)
        $startupLinks = @(Get-ChildItem -LiteralPath $startupDir -Filter '*.lnk' -File -ErrorAction SilentlyContinue)
        $menuLinks = @(Get-ChildItem -LiteralPath $programsMenuDir -Filter '*.lnk' -File -ErrorAction SilentlyContinue)
        $expectedDesktopCount = if ($ExpectDesktop) { 1 } else { 0 }
        $expectedStartupCount = if ($ExpectStartup) { 1 } else { 0 }
        Add-Result ($desktopLinks.Count -eq $expectedDesktopCount) ("[{0}] desktop has no duplicate shortcuts (count {1})" -f $Name, $desktopLinks.Count)
        Add-Result ($startupLinks.Count -eq $expectedStartupCount) ("[{0}] startup has no duplicate autostart entries (count {1})" -f $Name, $startupLinks.Count)
        Add-Result ($menuLinks.Count -eq 1) ("[{0}] Start menu has exactly one Dawnfold shortcut (count {1})" -f $Name, $menuLinks.Count)

        Add-Result (Test-Path -LiteralPath $dbPath) ("[{0}] database still exists after the upgrade" -f $Name)
        if (-not $LiveWal) {
            $dbAfter = if (Test-Path -LiteralPath $dbPath) { (Get-FileHash -LiteralPath $dbPath -Algorithm SHA256).Hash } else { '' }
            Add-Result ($dbAfter -eq $dbHash) ("[{0}] upgrade did not modify the live database" -f $Name)
        }
        Add-Result (Test-Path -LiteralPath $existingBackup) ("[{0}] earlier user backup is still present" -f $Name)
        $existingAfter = if (Test-Path -LiteralPath $existingBackup) { (Get-FileHash -LiteralPath $existingBackup -Algorithm SHA256).Hash } else { '' }
        Add-Result ($existingAfter -eq $existingHash) ("[{0}] earlier user backup is unchanged" -f $Name)

        $beforeInstall = @(Get-ChildItem -LiteralPath $backupsDir -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^before-install-\d{8}-\d{6}(-\d{6})?\.sqlite3$' })
        Add-Result ($beforeInstall.Count -eq 1) ("[{0}] upgrade wrote exactly one before-install-*.sqlite3 backup (found {1})" -f $Name, $beforeInstall.Count)
        if ($beforeInstall.Count -eq 1) {
            $walFlag = if ($LiveWal) { '1' } else { '0' }
            try {
                $verifyOutput = Invoke-HostPython -ScriptPath $verifyScript -Arguments @($programsDir, $dbPath, $walFlag)
                Add-Result $true ("[{0}] new installation lists and restores the migrated pre-install backup ({1})" -f $Name, ($verifyOutput.Trim()))
            } catch {
                Add-Result $false ("[{0}] new installation could not list and restore the pre-install backup: {1}" -f $Name, $_.Exception.Message)
            }
        }

        $dbHashBeforeUninstall = if (Test-Path -LiteralPath $dbPath) { (Get-FileHash -LiteralPath $dbPath -Algorithm SHA256).Hash } else { '' }
        $uninstaller = Join-Path $programsDir 'unins000.exe'
        if (Test-Path -LiteralPath $uninstaller) {
            $uninstallCode = Invoke-SetupProcess -FilePath $uninstaller -Arguments @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
            Add-Result ($uninstallCode -eq 0) ("[{0}] sandbox uninstaller exits 0 (got {1})" -f $Name, $uninstallCode)
            for ($i = 0; $i -lt 75 -and (Test-Path -LiteralPath $uninstaller); $i++) {
                Start-Sleep -Milliseconds 200
            }
        } else {
            Add-Result $false ("[{0}] expected sandbox uninstaller at {1}" -f $Name, $uninstaller)
        }
        Add-Result (-not (Test-Path -LiteralPath $exePath)) ("[{0}] uninstall removes the sandbox app executable" -f $Name)
        Add-Result (Test-Path -LiteralPath $dbPath) ("[{0}] uninstall leaves the user database in place" -f $Name)
        $dbAfterUninstall = if (Test-Path -LiteralPath $dbPath) { (Get-FileHash -LiteralPath $dbPath -Algorithm SHA256).Hash } else { '' }
        Add-Result ($dbAfterUninstall -eq $dbHashBeforeUninstall) ("[{0}] uninstall leaves the database bytes unchanged" -f $Name)
        Add-Result (Test-Path -LiteralPath $backupsDir) ("[{0}] uninstall leaves the backups directory in place" -f $Name)
        Add-Result (Test-Path -LiteralPath $existingBackup) ("[{0}] uninstall leaves the earlier user backup in place" -f $Name)
        $beforeAfterUninstall = @(Get-ChildItem -LiteralPath $backupsDir -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^before-install-\d{8}-\d{6}(-\d{6})?\.sqlite3$' })
        Add-Result ($beforeAfterUninstall.Count -ge 1) ("[{0}] uninstall keeps the pre-install backup available" -f $Name)
        Add-Result (-not (Test-Path -LiteralPath $desktopLink)) ("[{0}] uninstall removes the sandbox desktop shortcut" -f $Name)
        Add-Result (-not (Test-Path -LiteralPath $startupLink)) ("[{0}] uninstall removes the sandbox startup shortcut" -f $Name)
        Add-Result (-not (Test-Path -LiteralPath $menuLink)) ("[{0}] uninstall removes the sandbox Start menu shortcut" -f $Name)
        Add-Result (-not (Test-Path -LiteralPath $legacyDesktopLink) -and -not (Test-Path -LiteralPath $legacyStartupLink) -and -not (Test-Path -LiteralPath $legacyMenuLink)) ("[{0}] uninstall leaves no legacy PatchCue News shortcuts behind" -f $Name)
        $entryAfterUninstall = Get-UninstallEntry -AppId $appId
        for ($i = 0; $i -lt 25 -and $null -ne $entryAfterUninstall; $i++) {
            Start-Sleep -Milliseconds 200
            $entryAfterUninstall = Get-UninstallEntry -AppId $appId
        }
        Add-Result ($null -eq $entryAfterUninstall) ("[{0}] uninstall removes the sandbox Add/Remove Programs entry" -f $Name)
    } finally {
        if ($holder) {
            try {
                if (-not $holder.HasExited) { $holder.Kill() }
            } catch { }
        }
    }
}

function Test-InstallerBoundaryNames {
    param(
        [string]$Compiler,
        [string]$Sandbox
    )
    Write-Host ''
    Write-Host 'Scenario: installer-name-boundary (basename transition at 0.3.0)'
    $scenarioRoot = Join-Path $Sandbox 'scenario-installer-names'
    $stage = Join-Path $scenarioRoot 'stage'
    $output = Join-Path $scenarioRoot 'output'
    $programsDir = Join-Path $scenarioRoot 'Programs\PatchCue'
    $dataDir = Join-Path $scenarioRoot 'data'
    $programsMenuDir = Join-Path $scenarioRoot 'ProgramsMenu'
    $desktopDir = Join-Path $scenarioRoot 'Desktop'
    $startupDir = Join-Path $scenarioRoot 'Startup'
    New-Item -ItemType Directory -Force -Path $stage,$output,$programsMenuDir,$desktopDir,$startupDir | Out-Null
    New-Stage -Path $stage -Marker 'synthetic-installer-name-stage'
    $bootstrapper = Join-Path $scenarioRoot 'synthetic-webview.exe'
    [System.IO.File]::WriteAllText($bootstrapper, 'synthetic bootstrapper placeholder')
    $appId = 'PatchCue.SetupTest.installernames.' + $script:RunId
    $script:TestAppIds.Add($appId)
    $layout = @{
        AppId = $appId
        ProgramsDir = $programsDir
        DataDir = $dataDir
        ProgramsMenuDir = $programsMenuDir
        DesktopDir = $desktopDir
        StartupDir = $startupDir
    }
    $expectedNames = @(
        @{ Version = '0.2.99'; Name = 'PatchCue-Setup-0.2.99-x64.exe'; Wrong = 'Dawnfold-Setup-0.2.99-x64.exe' },
        @{ Version = '0.3.0';  Name = 'Dawnfold-Setup-0.3.0-x64.exe';  Wrong = 'PatchCue-Setup-0.3.0-x64.exe' },
        @{ Version = '0.3.1';  Name = 'Dawnfold-Setup-0.3.1-x64.exe';  Wrong = 'PatchCue-Setup-0.3.1-x64.exe' },
        @{ Version = '0.10.0'; Name = 'Dawnfold-Setup-0.10.0-x64.exe'; Wrong = 'PatchCue-Setup-0.10.0-x64.exe' }
    )
    foreach ($entry in $expectedNames) {
        $scriptPath = Join-Path $scenarioRoot ('installer-' + $entry.Version + '.iss')
        $copy = @{ Source = $issues; Destination = $scriptPath }
        foreach ($key in $layout.Keys) { $copy[$key] = $layout[$key] }
        New-SandboxScript @copy
        Invoke-Iscc -Compiler $Compiler -Script $scriptPath -Defines @{
            Version = $entry.Version; Stage = $stage; Bootstrapper = $bootstrapper; Output = $output
        }
        Add-Result (Test-Path -LiteralPath (Join-Path $output $entry.Name)) ("[installer-name-boundary] ISCC produced {0} for version {1}" -f $entry.Name, $entry.Version)
        Add-Result (-not (Test-Path -LiteralPath (Join-Path $output $entry.Wrong))) ("[installer-name-boundary] ISCC did not produce wrong-brand {0}" -f $entry.Wrong)
    }
}

# ---------------------------------------------------------------------------
# Static contract checks on the source tree.
# ---------------------------------------------------------------------------
$iss = Read-Text $issues
$build = Read-Text $buildScript
$programText = Read-Text $program
$policyText = Read-Text $releasePolicy
$updatesText = Read-Text $updatesPath
$sidebarText = Read-Text $sidebar
$desktopWindowText = Read-Text $desktopWindow
$receiptTabText = Read-Text $receiptTab
$localNewsText = Read-Text $localNews
$updatesText = Read-Text $updates
$visibleIdentityText = Read-Text $visibleIdentity
$desktopProjectText = Read-Text $desktopProject
$script:DesktopVersion = ([xml]$desktopProjectText).Project.PropertyGroup.Version
$pythonVersion = [regex]::Match((Read-Text (Join-Path $root 'patchcue/__init__.py')),
    '(?m)^__version__ = "([0-9]+\.[0-9]+\.[0-9]+)"').Groups[1].Value

Add-Result ($iss -match '(?m)^AppId=PatchCue\.News[ \t\r]*$') 'PatchCue.iss keeps the stable AppId=PatchCue.News'
Add-Result ($iss -match '(?m)^DefaultDirName=\{localappdata\}\\Programs\\PatchCue[ \t\r]*$') 'DefaultDirName stays under the per-user LocalAppData Programs directory'
Add-Result ($iss -match '(?m)^PrivilegesRequired=lowest[ \t\r]*$') 'PrivilegesRequired stays lowest (per-user install)'
Add-Result ($iss -match '(?m)^UsePreviousAppDir=yes[ \t\r]*$') 'Upgrades reuse the previous install directory (UsePreviousAppDir=yes)'
Add-Result ($iss -match '(?m)^UsePreviousTasks=yes[ \t\r]*$') 'Upgrades carry over previous shortcut/startup tasks (UsePreviousTasks=yes)'
Add-Result ($iss -match '(?m)^AppVersion=\{#[A-Za-z0-9_]+\}[ \t\r]*$') 'Installer version comes from /DVersion via AppVersion'
Add-Result ($iss -match '(?m)^VersionInfoVersion=\{#[A-Za-z0-9_]+\}\.0[ \t\r]*$') 'Installer file version metadata comes from /DVersion'
Add-Result ($iss -match '(?m)^OutputBaseFilename=\{#[A-Za-z0-9_]+\}[ \t\r]*$') 'Installer OutputBaseFilename uses the computed basename define'
$fileNameSignature = [regex]::Match($policyText, '\bstatic\s+string\s+FileName\s*\(\s*(?:System\.)?Version\s+(?<param>[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*')
$fileNameBody = if ($fileNameSignature.Success) { Get-CSharpMethodBody -Source $policyText -Index ($fileNameSignature.Index + $fileNameSignature.Length) } else { $null }
Add-Result ($null -ne $fileNameBody -and $fileNameBody -match 'DawnfoldFileNameVersion' -and $fileNameBody -match 'FilePrefix' -and $fileNameBody -match 'LegacyFilePrefix' -and $fileNameBody -match 'ToString\(\s*3\s*\)') 'ReleasePolicy.FileName selects the prefix from the 0.3.0 boundary and keeps three-part version text'
Add-Result ($policyText.Contains('"Dawnfold-Setup-"') -and $policyText.Contains('"PatchCue-Setup-"') -and $policyText -match 'new\s*\(\s*0\s*,\s*3\s*,\s*0\s*\)') 'ReleasePolicy defines PatchCue-Setup- below 0.3.0 and Dawnfold-Setup- from 0.3.0 onward'
Add-Result ($iss -match '(?m)^#define InstallerBaseName "PatchCue-Setup-" \+ Version \+ "-x64"[ \t\r]*$' -and $iss -match '(?m)^#define InstallerBaseName "Dawnfold-Setup-" \+ Version \+ "-x64"[ \t\r]*$' -and $iss -match 'VersionMajor\s*>\s*0' -and $iss -match 'VersionMinor\s*>=\s*3') 'PatchCue.iss computes PatchCue-Setup- below 0.3.0 and Dawnfold-Setup- from 0.3.0 onward'
Add-Result ($build.Contains('Dawnfold-Setup-$version-x64') -and $build.Contains('PatchCue-Setup-$version-x64') -and $build.Contains("[version]`$version -ge [version]'0.3.0'")) 'build.ps1 computes PatchCue-Setup- below 0.3.0 and Dawnfold-Setup- from 0.3.0 onward'
Add-Result ($updatesText -notmatch 'EnumerateFiles\(channel,\s*"PatchCue-Setup-\*-x64\.exe"\)' -and $updatesText -match 'EnumerateFiles\(channel,\s*"\*-Setup-\*-x64\.exe"\)') 'Updates.FindLocal discovers both legacy and Dawnfold basenames through ReleasePolicy.ParseFileName'
Add-Result ($iss -match '(?m)^AppMutex=Local\\PatchCue\.News\.8765[ \t\r]*$') 'AppMutex stays Local\PatchCue.News.8765'
Add-Result ($programText.Contains('Local\PatchCue.News.{options.Port}')) 'AppMutex name matches the desktop single-instance mutex in Program.cs'
Add-Result ($iss.Contains("AppMutexName = 'Local\PatchCue.News.8765'")) 'Pascal mutex quiescence check uses the same app mutex name'
$tasksMatch = [regex]::Match($iss, '(?ms)^\[Tasks\][ \t\r]*\r?\n(?<body>.*?)^\[')
$tasksBody = if ($tasksMatch.Success) { $tasksMatch.Groups['body'].Value } else { '' }
Add-Result ($tasksBody -match '(?m)^Name: "desktopicon"; Description: "[^"]+"; Flags: unchecked[ \t\r]*$') 'Task "desktopicon" keeps its name and default-off choice'
Add-Result ($tasksBody -match '(?m)^Name: "startup"; Description: "[^"]+"; Flags: unchecked[ \t\r]*$') 'Task "startup" keeps its name and default-off choice'
Add-Result ($tasksBody -match '(?m)^Name: "startup"; Description: "Open Dawnfold when I sign in"; Flags: unchecked[ \t\r]*$') 'Task "startup" visible description uses Dawnfold'

# Dawnfold visible identity in the installer and desktop shell.
Add-Result ($iss -match '(?m)^AppName=Dawnfold[ \t\r]*$') 'Installer visible AppName is Dawnfold'
Add-Result ($iss -match '(?m)^AppPublisher=Dawnfold[ \t\r]*$') 'Installer visible AppPublisher is Dawnfold'
Add-Result ($iss -match '(?m)^AppComments=A personal newspaper[ \t\r]*$') 'Installer Add/Remove Programs comments show the A personal newspaper tagline'
Add-Result ($iss -match '(?m)^DefaultGroupName=Dawnfold[ \t\r]*$') 'Default Start menu group display name is Dawnfold'
Add-Result ($iss -match '(?m)^Name: "\{userprograms\}\\Dawnfold"; Filename: "\{app\}\\PatchCue\.Desktop\.exe"[ \t\r]*$') 'Start menu shortcut uses the Dawnfold label and the unchanged binary'
Add-Result ($iss -match '(?m)^Name: "\{userdesktop\}\\Dawnfold"; Filename: "\{app\}\\PatchCue\.Desktop\.exe"; Tasks: desktopicon[ \t\r]*$') 'Desktop shortcut is Dawnfold and still tied to the desktopicon task'
Add-Result ($iss -match '(?m)^Name: "\{userstartup\}\\Dawnfold"; Filename: "\{app\}\\PatchCue\.Desktop\.exe"; Tasks: startup[ \t\r]*$') 'Startup shortcut is Dawnfold and still tied to the startup task'
$iconsMatch = [regex]::Match($iss, '(?ms)^\[Icons\][ \t\r]*\r?\n(?<body>.*?)^\[')
$iconsBody = if ($iconsMatch.Success) { $iconsMatch.Groups['body'].Value } else { '' }
Add-Result ($iconsBody.Length -gt 0 -and $iconsBody -notmatch 'PatchCue News') 'No [Icons] shortcut keeps the old PatchCue News display label'
$deleteMatch = [regex]::Match($iss, '(?ms)^\[InstallDelete\][ \t\r]*\r?\n(?<body>.*?)^\[')
$deleteBody = if ($deleteMatch.Success) { $deleteMatch.Groups['body'].Value } else { '' }
Add-Result ($deleteBody -match '(?m)^Type: files; Name: "\{userprograms\}\\PatchCue News\.lnk"[ \t\r]*$') '[InstallDelete] removes the legacy PatchCue News Start menu shortcut'
Add-Result ($deleteBody -match '(?m)^Type: files; Name: "\{userdesktop\}\\PatchCue News\.lnk"[ \t\r]*$') '[InstallDelete] removes the legacy PatchCue News desktop shortcut'
Add-Result ($deleteBody -match '(?m)^Type: files; Name: "\{userstartup\}\\PatchCue News\.lnk"[ \t\r]*$') '[InstallDelete] removes the legacy PatchCue News startup shortcut'
$installDeleteIndex = $iss.IndexOf("`n[InstallDelete]")
$iconsIndex = $iss.IndexOf("`n[Icons]")
Add-Result ($installDeleteIndex -gt 0 -and $installDeleteIndex -lt $iconsIndex) 'Legacy shortcut cleanup is processed before [Icons] creates the Dawnfold shortcuts'
Add-Result ($iss -match '(?m)^Filename: "\{app\}\\PatchCue\.Desktop\.exe"; Description: "Open Dawnfold"; Flags: nowait postinstall[ \t\r]*$') 'Post-install launch entry shows Open Dawnfold and keeps the binary'
Add-Result ($iss.Contains("'Dawnfold is still running. Close Dawnfold, then run this installer again. Existing data was not changed.'")) 'Running-instance abort message uses Dawnfold'
Add-Result ($iss.Contains('Dawnfold could not create and validate a restorable pre-install backup')) 'Pre-install backup failure messages use Dawnfold'
Add-Result ($iss -notmatch "'PatchCue" -and $iss -notmatch 'launching PatchCue' -and $iss -notmatch 'Open PatchCue' -and $iss -notmatch 'Close PatchCue') 'Installer messages and visible labels no longer address PatchCue by name'

Add-Result ($visibleIdentityText.Contains('Name = "Dawnfold"') -and $visibleIdentityText.Contains('Tagline = "A personal newspaper"')) 'VisibleIdentity defines the Dawnfold name and A personal newspaper tagline'
Add-Result ($visibleIdentityText.Contains('WindowTitle = Name + " ' + [char]0x2014 + ' " + Tagline')) 'Window title combines Dawnfold with the tagline'
Add-Result ($visibleIdentityText.Contains('TabLabel = "D A W N F O L D"')) 'Tab label spells Dawnfold in the existing spaced style'
Add-Result ($desktopWindowText.Contains('Text = VisibleIdentity.WindowTitle') -and $desktopWindowText.Contains('AccessibleName = VisibleIdentity.Name')) 'Desktop window title and accessible name use the Dawnfold identity'
Add-Result ($desktopWindowText.Contains('menu.Items.Add(VisibleIdentity.Exit')) 'Sidebar context menu exits Dawnfold'
Add-Result ($desktopWindowText.Contains('VisibleIdentity.UpdatePrompt')) 'Update confirmation prompt uses Dawnfold'
Add-Result ($desktopWindowText -notmatch '"PatchCue News"|"Exit PatchCue"|restart PatchCue') 'Desktop window has no old PatchCue News visible labels'
Add-Result ($desktopWindowText.Contains('Path.Combine(profileDirectory, "WebView2")') -and
    $programText.Contains('"PatchCue")') -and $programText.Contains('database + ".dawnfold-desktop"')) `
    'WebView2 keeps the installed data directory and isolates an explicit news database'
Add-Result ($receiptTabText.Contains('AccessibleName = VisibleIdentity.OpenTab') -and $receiptTabText.Contains('AccessibleDescription = VisibleIdentity.Tagline')) 'Receipt tab accessibility labels use Dawnfold and its tagline'
Add-Result ($receiptTabText.Contains('graphics.DrawString(VisibleIdentity.TabLabel,')) 'Receipt tab paints the Dawnfold label'
Add-Result ($receiptTabText -notmatch 'P A T C H C U E|Open PatchCue') 'Receipt tab no longer paints the old PatchCue label'
Add-Result ($programText.Contains('VisibleIdentity.AlreadyRunning') -and $programText -notmatch '"PatchCue News"|"PatchCue is already running') 'Single-instance message uses Dawnfold'
Add-Result ($localNewsText -notmatch 'PatchCue service|PatchCue could not start|PatchCue port' -and $localNewsText.Contains('VisibleIdentity.Name')) 'Desktop service error messages use Dawnfold'
Add-Result ($localNewsText.Contains('"patchcue-news"') -and $localNewsText.Contains('"PATCHCUE_PYTHON"') -and $localNewsText.Contains('"PATCHCUE_INSTANCE"') -and $localNewsText.Contains('"-m", "patchcue"')) 'Service token, environment variables and python -m patchcue launch stay unchanged'
Add-Result ($localNewsText.Contains('"patchcue", "__main__.py"')) 'Desktop source lookup keeps the patchcue Python package root'
Add-Result ($updatesText.Contains('"PatchCue", "releases"') -and $updatesText.Contains('"*-Setup-*-x64.exe"') -and $updatesText.Contains('release.pub') -and $updatesText.Contains('release-source.txt')) 'Update channel retains the trusted key and accepts both product generations'
Add-Result ($updatesText.Contains('"Dawnfold could not start the verified installer."') -and $updatesText -notmatch '"PatchCue could not start') 'Update installer error uses Dawnfold'
Add-Result ($updatesText.Contains('"https://api.github.com/repos/') -and $updatesText.Contains('"https://github.com/')) 'Update release URLs are unchanged'
Add-Result ($script:DesktopVersion -and $script:DesktopVersion -eq $pythonVersion -and
    $desktopProjectText -notmatch '<(?:AssemblyName|RootNamespace)>') 'Desktop version matches the Python release and preserves the PatchCue.Desktop assembly identity'
Add-Result ($desktopProjectText.Contains('<AssemblyTitle>Dawnfold</AssemblyTitle>') -and $desktopProjectText.Contains('<Product>Dawnfold</Product>') -and $desktopProjectText.Contains('<Company>Dawnfold</Company>') -and $desktopProjectText.Contains('<Description>A personal newspaper</Description>')) 'Desktop executable metadata shows Dawnfold and its tagline'

Add-Result ($iss.Contains("BackupPrefix = 'before-install-'")) 'Installer backup prefix is before-install-'
Add-Result ($iss.Contains("NewsDatabaseName = 'news.sqlite3'")) 'Installer backup targets news.sqlite3'
Add-Result ($iss.Contains("ExpandConstant('{localappdata}\PatchCue')")) 'Installer reads the database from %LOCALAPPDATA%\PatchCue'
Add-Result ($iss.Contains("+ 'backups'")) 'Installer writes backups under the user backups directory'
Add-Result ($iss.Contains("ExpandConstant('{app}\python\python.exe')")) 'Installer uses the new bundled Python runtime for the snapshot'
Add-Result ($iss.Contains('from patchcue import backup') -and $iss.Contains('backup.backup(source, temporary)')) 'Pre-install snapshot uses the app SQLite online backup API'
Add-Result ($iss.Contains('Newsroom(temporary)')) 'Pre-install copy is migrated with the prior schema migration before being offered'
Add-Result ($iss.Contains('backup.validate(temporary, NEWS_DB_ID, NEWS_SCHEMA_VERSION)')) 'Pre-install backup is validated against the current schema before publishing'
Add-Result ($iss.Contains('os.replace(temporary, destination)')) 'Validated backup is published atomically at its final before-install name'
Add-Result ($iss -match 'CurStep = ssPostInstall' -and $iss -match 'procedure CurStepChanged\(CurStep: TSetupStep\)') 'Pre-install snapshot runs at ssPostInstall, before the post-install launch'
Add-Result ($iss.Contains('RaiseException(')) 'Backup failure aborts setup instead of silently continuing'
Add-Result ($iss -notmatch 'FileCopy\(|CopyFile\(' ) 'Installer no longer uses raw FileCopy for the database snapshot'
Add-Result ($iss -notmatch 'ssInstall') 'Installer does not copy the database at ssInstall with raw file operations'
Add-Result ($iss.Contains('PrepareToInstall') -and $iss.Contains('CheckForMutexes(AppMutexName)') -and $iss.Contains('WaitForAppMutex')) 'Installer waits for the app mutex and aborts with a clear message if Dawnfold is still running'
Add-Result ($sidebarText.Contains('NEWS_SCHEMA_VERSION = 2')) '0.3.0 news schema version is 2'
Add-Result ($sidebarText.Contains('base / "PatchCue" / "news.sqlite3"')) 'Database location matches PatchCue sidebar default_state_path'
Add-Result ($sidebarText.Contains('before-install')) 'Backup filename is recognized by Newsroom.backups()'
Add-Result ($iss -notmatch '(?m)^\[UninstallDelete\]') 'Installer has no [UninstallDelete] section that could remove user data'
$filesMatch = [regex]::Match($iss, '(?ms)^\[Files\][ \t\r]*\r?\n(?<body>.*?)^\[')
$filesBody = if ($filesMatch.Success) { $filesMatch.Groups['body'].Value } else { '' }
Add-Result ($filesBody.Length -gt 0 -and $filesBody -notmatch 'localappdata|news\.sqlite3|backups') 'Installer [Files] entries never target the user database directory'
Add-Result ($iss -match '(?m)^Source: "\{#Bootstrapper\}"; DestDir: "\{tmp\}"; Flags: deleteafterinstall; Check: NeedsWebView[ \t\r]*$') 'WebView2 bootstrapper remains a checked temporary payload'
Add-Result ($iss -match '(?m)^Filename: "\{tmp\}\\MicrosoftEdgeWebview2Setup\.exe"; Parameters: "/silent /install"; Flags: waituntilterminated; Check: NeedsWebView[ \t\r]*$') 'WebView2 bootstrapper run remains guarded by NeedsWebView'
Add-Result ($iss -match '(?m)^Filename: "\{app\}\\PatchCue\.Desktop\.exe"; Description: "Open Dawnfold"; Flags: nowait postinstall[ \t\r]*$') 'Post-install launch entry keeps the PatchCue.Desktop binary with a Dawnfold label'

Add-Result ($build.Contains($script:PinnedPythonHash)) 'build.ps1 keeps the pinned Python 3.13.12 SHA-256'
Add-Result ($build.Contains('CN=Microsoft Corporation')) 'build.ps1 keeps the Microsoft WebView2 bootstrapper signature check'
Add-Result ($build.Contains('[switch]$Offline')) 'build.ps1 exposes an -Offline switch for cached prerequisites'
Add-Result ($build.Contains('[string]$Tools')) 'build.ps1 accepts an explicit -Tools cache path'
Add-Result ($build.Contains('[string]$KeyFile')) 'build.ps1 accepts an explicit -KeyFile signing-key path'
Add-Result ($build.Contains('[string]$Output')) 'build.ps1 accepts an explicit -Output directory'
Add-Result ($build.Contains('[string]$Assets')) 'build.ps1 accepts an explicit -Assets restore-assets path'
Add-Result ($build.Contains('[string]$WebViewPackage')) 'build.ps1 accepts an explicit -WebViewPackage directory'
Add-Result ($build.Contains('[string]$TempRoot')) 'build.ps1 accepts an explicit -TempRoot staging directory'
Add-Result ($build -match '\$keyFile = if \(\$KeyFile\)' -and $build -match '\$output = if \(\$Output\)' -and $build -match '\$tools = if \(\$Tools\)') 'build.ps1 uses the explicit key, output and tools arguments'
Add-Result ($build.Contains('Offline prerequisite missing')) 'build.ps1 reports missing offline prerequisites by name'
Add-Result ($build.IndexOf('Offline prerequisite missing') -lt $build.IndexOf('Initialize the release key once')) 'build.ps1 checks offline prerequisites before reading or requiring the release key'
Add-Result ($build.Contains('--no-restore')) 'build.ps1 -Offline avoids the network during dotnet publish'
Add-Result ($build.Contains('Get-AuthenticodeSignature')) 'build.ps1 inspects Authenticode signatures'
Add-Result ($build -match 'Authenticode signature:') 'build.ps1 reports the installer Authenticode status'
Add-Result ($build.Contains('release.pub') -and $build.Contains('ExportSubjectPublicKeyInfo')) 'build.ps1 still writes the updater public key release.pub'
Add-Result ($build.Contains('SignData') -and $build.Contains('VerifyData') -and $build.Contains('.sig')) 'build.ps1 still creates and verifies the RSA release .sig file'

# ---------------------------------------------------------------------------
# Preflight report (read-only).
# ---------------------------------------------------------------------------
$resolvedIscc = Find-Iscc -Requested $Iscc
$resolvedPython = Find-Python -Requested $Python
if (Test-HostPython -Path $resolvedPython) {
    $script:HostPython = $resolvedPython
} else {
    $resolvedPython = $null
}
Write-Host ''
Write-Host 'Preflight report (read-only; the real Dawnfold (PatchCue.News) install is never launched):'
Write-Host '  Unsigned installer: build.ps1 does not Authenticode-sign the setup .exe; it reports Get-AuthenticodeSignature and writes only the RSA .sig release signature used by Updates.cs.'
$toolCache = Join-Path $env:TEMP 'patchcue-distribution'
$cachedPython = Join-Path $toolCache 'python-embed.zip'
if (Test-Path -LiteralPath $cachedPython) {
    $cachedHash = (Get-FileHash -LiteralPath $cachedPython -Algorithm SHA256).Hash
    $hashState = if ($cachedHash -eq $script:PinnedPythonHash) { 'matches pinned SHA-256' } else { 'DOES NOT match pinned SHA-256' }
    Write-Host ("  Offline prerequisite Python embed zip: present at {0} ({1})" -f $cachedPython, $hashState)
} else {
    Write-Host ("  Offline prerequisite Python embed zip: missing at {0} (build.ps1 downloads it when online)" -f $cachedPython)
}
$cachedWebview = Join-Path $toolCache 'MicrosoftEdgeWebview2Setup.exe'
if (Test-Path -LiteralPath $cachedWebview) {
    if (Get-Command 'Get-AuthenticodeSignature' -ErrorAction SilentlyContinue) {
        try {
            $webviewSignature = Get-AuthenticodeSignature -LiteralPath $cachedWebview
            $signer = if ($webviewSignature.SignerCertificate) { $webviewSignature.SignerCertificate.Subject } else { '(no signer)' }
            Write-Host ("  Offline prerequisite WebView2 bootstrapper: present at {0} (Authenticode {1}; {2})" -f $cachedWebview, $webviewSignature.Status, $signer)
        } catch {
            Write-Host ("  Offline prerequisite WebView2 bootstrapper: present at {0}; signature unreadable: {1}" -f $cachedWebview, $_.Exception.Message)
        }
    } else {
        Write-Host ("  Offline prerequisite WebView2 bootstrapper: present at {0}; Authenticode cmdlet unavailable" -f $cachedWebview)
    }
} else {
    Write-Host ("  Offline prerequisite WebView2 bootstrapper: missing at {0} (moving Microsoft link; signature-checked when downloaded)" -f $cachedWebview)
}
$nugetWebView = Join-Path $env:USERPROFILE '.nuget/packages/microsoft.web.webview2/1.0.3800.47'
Write-Host ("  Offline prerequisite NuGet Microsoft.Web.WebView2 1.0.3800.47: {0}" -f $(if (Test-Path -LiteralPath $nugetWebView) { 'present' } else { 'missing' }))
$assetsFile = Join-Path $root 'desktop\obj\project.assets.json'
Write-Host ("  Offline prerequisite NuGet restore assets desktop\obj\project.assets.json: {0}" -f $(if (Test-Path -LiteralPath $assetsFile) { 'present' } else { 'missing (needed for -Offline)' }))
$dotnetCommand = Get-Command 'dotnet' -ErrorAction SilentlyContinue
Write-Host ("  Offline prerequisite .NET 10 SDK (dotnet): {0}" -f $(if ($dotnetCommand) { 'present on PATH' } else { 'missing from PATH' }))
Write-Host ("  Offline prerequisite Inno Setup compiler (ISCC.exe): {0}" -f $(if ($resolvedIscc) { $resolvedIscc } else { 'missing (compile/migration checks skipped)' }))
Write-Host ("  Sandbox host Python 3.11+ (for SQLite fixtures and restore checks): {0}" -f $(if ($script:HostPython) { $script:HostPython } else { 'missing (compile/migration checks skipped)' }))
Write-Host '  Build/signing isolation parameters: -Tools, -KeyFile, -Output, -Assets, -WebViewPackage, -TempRoot'
Write-Host '  Offline target prerequisite: Windows 10 1809+ x64 and WebView2 Runtime. Python and .NET are bundled; without WebView2 Runtime the bundled Microsoft bootstrapper itself needs internet unless the runtime is preinstalled or replaced by an offline/standalone installer.'

# ---------------------------------------------------------------------------
# Sandboxed checks (disposable paths only; no real profile or install).
# ---------------------------------------------------------------------------
$sandbox = $null
try {
    if ($StaticOnly) {
        Write-Host ''
        Write-Host 'SKIP: -StaticOnly was requested; build-isolation probe and migration scenarios were not run.'
    } else {
        $sandbox = Join-Path ([System.IO.Path]::GetTempPath()) ('patchcue-setup-test-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Force -Path $sandbox | Out-Null
        Write-Host ''
        Write-Host ("Using disposable sandbox: {0}" -f $sandbox)
        Test-BuildIsolationProbe -SandboxRoot $sandbox
        if (-not $resolvedIscc) {
            Write-Host ''
            Write-Host 'SKIP: ISCC.exe (Inno Setup 6) was not found; compile and migration scenarios were not run.'
        } elseif (-not $script:HostPython) {
            Write-Host ''
            Write-Host 'SKIP: Python 3.11+ was not found; compile and migration scenarios were not run.'
        } else {
            $scenarios = @(
                @{ Name = 'both';         OldTasks = 'desktopicon,startup'; ExpectDesktop = $true;  ExpectStartup = $true;  CustomDirName = '';                            LiveWal = $true;  SeedLegacyShortcuts = $false },
                @{ Name = 'desktop-only'; OldTasks = 'desktopicon';        ExpectDesktop = $true;  ExpectStartup = $false; CustomDirName = '';                            LiveWal = $false; SeedLegacyShortcuts = $false },
                @{ Name = 'none';         OldTasks = '';                   ExpectDesktop = $false; ExpectStartup = $false; CustomDirName = '';                            LiveWal = $false; SeedLegacyShortcuts = $true  },
                @{ Name = 'custom-dir';   OldTasks = 'desktopicon,startup'; ExpectDesktop = $true;  ExpectStartup = $true;  CustomDirName = 'Custom Install\PatchCue Custom'; LiveWal = $false; SeedLegacyShortcuts = $false }
            )
            foreach ($scenario in $scenarios) {
                try {
                    $customDir = ''
                    if ($scenario.CustomDirName) {
                        $customDir = Join-Path (Join-Path $sandbox ("scenario-" + $scenario.Name)) $scenario.CustomDirName
                    }
                    $scenarioArguments = @{
                        Name = $scenario.Name
                        OldTasks = $scenario.OldTasks
                        ExpectDesktop = [bool]$scenario.ExpectDesktop
                        ExpectStartup = [bool]$scenario.ExpectStartup
                        CustomDir = $customDir
                        LiveWal = [bool]$scenario.LiveWal
                        SeedLegacyShortcuts = [bool]$scenario.SeedLegacyShortcuts
                        Compiler = $resolvedIscc
                        Sandbox = $sandbox
                    }
                    Test-MigrationScenario @scenarioArguments
                } catch {
                    Add-Result $false ("[{0}] scenario failed: {1}" -f $scenario.Name, $_.Exception.Message)
                }
            }
            try {
                Test-InstallerBoundaryNames -Compiler $resolvedIscc -Sandbox $sandbox
            } catch {
                Add-Result $false ("[installer-name-boundary] scenario failed: {0}" -f $_.Exception.Message)
            }
        }
    }
} finally {
    foreach ($process in $script:ActiveProcesses) {
        try {
            if (-not $process.HasExited) { $process.Kill() }
        } catch { }
    }
    foreach ($testAppId in $script:TestAppIds) {
        foreach ($registryRoot in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\',
                'HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\')) {
            $uninstallKey = $registryRoot + $testAppId + '_is1'
            if (Test-Path -LiteralPath $uninstallKey) {
                Remove-Item -LiteralPath $uninstallKey -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    if ($sandbox -and (Test-Path -LiteralPath $sandbox) -and -not $KeepSandbox) {
        for ($attempt = 0; $attempt -lt 20; $attempt++) {
            if (-not (Test-Path -LiteralPath $sandbox)) { break }
            try {
                Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction Stop
            } catch {
                Start-Sleep -Milliseconds 250
            }
        }
        if (Test-Path -LiteralPath $sandbox) {
            Write-Host ("Note: temporary sandbox was left in place: {0}" -f $sandbox)
        }
    } elseif ($sandbox -and $KeepSandbox) {
        Write-Host ("Sandbox kept at: {0}" -f $sandbox)
    }
}

Write-Host ''
Write-Host ("Checks passed: {0}; failed: {1}" -f $script:Passed, $script:Failures.Count)
if ($script:Failures.Count -gt 0) {
    Write-Host 'Failed checks:'
    foreach ($failure in $script:Failures) {
        Write-Host ('  - ' + $failure)
    }
    exit 1
}
exit 0
