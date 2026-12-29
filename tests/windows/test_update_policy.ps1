#requires -Version 5.1
<#
U03 offline update-policy acceptance suite.

This script compiles desktop/Updates.cs, desktop/ReleasePolicy.cs and
tests/windows/UpdatePolicyHarness.cs into a temporary test assembly whose
assembly version is 0.2.0.0 (the simulated installed application version).
The real desktop project is not built or started.

Safety properties:
- Disposable RSA test keys are generated in memory by the harness only.
- No real release key, real staged 0.2.1 installer, real release channel,
  user profile data, release feed, or network endpoint is used.
- All fixtures, NuGet state and build output live in one fresh temp directory.
- The harness never calls Install on a validly signed artifact, so it never
  reaches Process.Start (no real or synthetic installer execution).
#>
[CmdletBinding()]
param(
    [switch]$KeepTemp,
    [string]$Dotnet = 'dotnet'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Invoke-NativeCaptured {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    $PSNativeCommandUseErrorActionPreference = $false
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $raw = & $FilePath @Arguments 2>&1
        $code = $LASTEXITCODE
        $lines = @()
        foreach ($item in $raw) {
            $lines += [string]$item
        }
    }
    finally {
        $ErrorActionPreference = $previous
    }

    return [pscustomobject]@{ ExitCode = $code; Lines = $lines }
}

$exitCode = 0
$tempRoot = [IO.Path]::GetTempPath()
$runDir = Join-Path $tempRoot ('patchcue-u03-' + [Guid]::NewGuid().ToString('N'))

try {
    $dotnetCommand = Get-Command -Name $Dotnet -ErrorAction SilentlyContinue
    if ($null -eq $dotnetCommand) {
        throw "The .NET SDK command '$Dotnet' was not found. The harness needs a .NET SDK 6 or newer to compile the policy sources."
    }
    $dotnetPath = $dotnetCommand.Source
    if ([string]::IsNullOrWhiteSpace($dotnetPath)) {
        $dotnetPath = $dotnetCommand.Definition
    }

    $sdkResult = Invoke-NativeCaptured -FilePath $dotnetPath -Arguments @('--list-sdks')
    if ($sdkResult.ExitCode -ne 0) {
        throw "Could not query installed .NET SDKs (exit code $($sdkResult.ExitCode))."
    }

    $sdkMajor = 0
    foreach ($line in $sdkResult.Lines) {
        if ($line -match '^\s*(\d+)\.\d+\.\d+') {
            $value = [int]$Matches[1]
            if ($value -gt $sdkMajor) { $sdkMajor = $value }
        }
    }
    if ($sdkMajor -lt 6) {
        throw "A .NET SDK 6 or newer is required; found: $($sdkResult.Lines -join '; ')"
    }
    $targetFramework = 'net' + $sdkMajor + '.0'

    $repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $desktopDir = Join-Path $repoRoot 'desktop'
    $updatesCs = Join-Path $desktopDir 'Updates.cs'
    $releasePolicyCs = Join-Path $desktopDir 'ReleasePolicy.cs'
    $harnessCs = Join-Path $PSScriptRoot 'UpdatePolicyHarness.cs'

    foreach ($required in @($updatesCs, $releasePolicyCs, $harnessCs)) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            throw "Required source file not found: $required"
        }
    }

    $srcDir = Join-Path $runDir 'src'
    $emptyFeed = Join-Path $srcDir 'empty-feed'
    $outDir = Join-Path $runDir 'out'
    $packagesDir = Join-Path $runDir 'packages'
    $dotnetHome = Join-Path $runDir 'dotnet-home'
    $workDir = Join-Path $runDir 'work'

    New-Item -ItemType Directory -Force -Path $srcDir, $emptyFeed, $outDir, $packagesDir, $dotnetHome, $workDir | Out-Null

    Copy-Item -LiteralPath $updatesCs -Destination (Join-Path $srcDir 'Updates.cs')
    Copy-Item -LiteralPath $releasePolicyCs -Destination (Join-Path $srcDir 'ReleasePolicy.cs')
    Copy-Item -LiteralPath $harnessCs -Destination (Join-Path $srcDir 'UpdatePolicyHarness.cs')

    $projectPath = Join-Path $srcDir 'UpdatePolicyHarness.csproj'
    $projectXml = @"
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>$targetFramework</TargetFramework>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <GenerateAssemblyInfo>false</GenerateAssemblyInfo>
    <EnableDefaultCompileItems>false</EnableDefaultCompileItems>
    <AssemblyName>UpdatePolicyHarness</AssemblyName>
    <Deterministic>true</Deterministic>
    <DebugType>none</DebugType>
    <DebugSymbols>false</DebugSymbols>
    <Optimize>true</Optimize>
    <InvariantGlobalization>true</InvariantGlobalization>
  </PropertyGroup>
  <ItemGroup>
    <Compile Include="UpdatePolicyHarness.cs" />
    <Compile Include="Updates.cs" />
    <Compile Include="ReleasePolicy.cs" />
  </ItemGroup>
</Project>
"@
    Set-Content -LiteralPath $projectPath -Value $projectXml -Encoding Ascii

    $nugetPath = Join-Path $srcDir 'NuGet.config'
    $emptyFeedXml = [System.Security.SecurityElement]::Escape($emptyFeed)
    $nugetXml = @"
<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <packageSources>
    <clear />
    <add key="empty-local-feed" value="$emptyFeedXml" />
  </packageSources>
</configuration>
"@
    Set-Content -LiteralPath $nugetPath -Value $nugetXml -Encoding Ascii

    $env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
    $env:DOTNET_NOLOGO = '1'
    $env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
    $env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = '1'
    $env:DOTNET_CLI_UI_LANGUAGE = 'en'
    $env:MSBUILDDISABLENODEREUSE = '1'
    $env:DOTNET_CLI_HOME = $dotnetHome

    Write-Host "Compiling offline policy harness ($targetFramework) in $runDir"
    $restore = Invoke-NativeCaptured -FilePath $dotnetPath -Arguments @(
        'restore', $projectPath, '--configfile', $nugetPath, '--packages', $packagesDir, '--nologo', '-v:minimal', '-p:NuGetAudit=false'
    )
    foreach ($line in $restore.Lines) { Write-Host $line }
    if ($restore.ExitCode -ne 0) {
        throw "Offline dotnet restore failed with exit code $($restore.ExitCode)."
    }

    $build = Invoke-NativeCaptured -FilePath $dotnetPath -Arguments @(
        'build', $projectPath, '--no-restore', '-c', 'Release', '-o', $outDir,
        '--nologo', '-v:minimal', '-p:UseSharedCompilation=false'
    )
    foreach ($line in $build.Lines) { Write-Host $line }
    if ($build.ExitCode -ne 0) {
        throw "dotnet build failed with exit code $($build.ExitCode)."
    }

    $harnessDll = Join-Path $outDir 'UpdatePolicyHarness.dll'
    if (-not (Test-Path -LiteralPath $harnessDll -PathType Leaf)) {
        throw "Compiled harness not found: $harnessDll"
    }

    Write-Host '--- UpdatePolicyHarness ---'
    $run = Invoke-NativeCaptured -FilePath $dotnetPath -Arguments @($harnessDll, '--work-root', $workDir)
    foreach ($line in $run.Lines) { Write-Host $line }

    $passLines = 0
    $failLines = 0
    $summary = $null
    foreach ($line in $run.Lines) {
        if ($line -match '^PASS\s+\S+') { $passLines++ }
        elseif ($line -match '^FAIL\s+\S+') { $failLines++ }
        elseif ($line -match '^SUMMARY total=(\d+) passed=(\d+) failed=(\d+)$') {
            $summary = [pscustomobject]@{
                Total = [int]$Matches[1]
                Passed = [int]$Matches[2]
                Failed = [int]$Matches[3]
            }
        }
    }

    if ($run.ExitCode -ne 0) {
        throw "UpdatePolicyHarness exited with code $($run.ExitCode)."
    }
    if ($null -eq $summary) {
        throw 'UpdatePolicyHarness did not print a SUMMARY line.'
    }
    if ($summary.Failed -ne 0 -or $summary.Total -ne $summary.Passed) {
        throw "Harness reported failures: total=$($summary.Total) passed=$($summary.Passed) failed=$($summary.Failed)."
    }
    if ($summary.Total -lt 25) {
        throw "Unexpectedly small check count: $($summary.Total)."
    }
    if ($failLines -ne 0 -or $passLines -ne $summary.Passed) {
        throw "PASS/FAIL line counts ($passLines/$failLines) do not match the summary."
    }

    Write-Host ("Update policy acceptance suite passed: {0} checks." -f $summary.Total)
}
catch {
    Write-Host ("ERROR: " + $_.Exception.Message)
    $exitCode = 1
}
finally {
    if ($KeepTemp) {
        Write-Host "Temporary test directory kept at: $runDir"
    }
    elseif (Test-Path -LiteralPath $runDir) {
        try {
            Remove-Item -LiteralPath $runDir -Recurse -Force -ErrorAction Stop
        }
        catch {
            Write-Warning "Could not remove temporary directory '$runDir': $($_.Exception.Message)"
        }
    }
}

exit $exitCode
