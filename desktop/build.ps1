param(
    [string]$Compiler = 'ISCC.exe',
    [string]$Sdk = 'dotnet',
    [string]$Repository,
    [switch]$InitializeSigningKey,
    [switch]$Offline,
    [string]$Tools,
    [string]$KeyFile,
    [string]$Output,
    [string]$Assets,
    [string]$WebViewPackage,
    [string]$TempRoot
)
$ErrorActionPreference = 'Stop'
$project = Join-Path $PSScriptRoot 'PatchCue.Desktop.csproj'
$root = Split-Path $PSScriptRoot
$version = ([xml](Get-Content $project -Raw)).Project.PropertyGroup.Version
if ($version -notmatch '^\d+\.\d+\.\d+$') {
    throw 'The desktop project Version must have three numeric parts, for example 0.2.1.'
}
if ($Repository -and $Repository -notmatch '^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$') {
    throw 'Use the GitHub repository in owner/name format.'
}

# Every build and signing location can be redirected with an explicit argument so
# isolated/test builds never need the real release key, repository output, tool
# cache, NuGet cache or restore assets. The fallbacks preserve the release build
# behavior when the arguments are omitted.
$output = if ($Output) { $Output } else { Join-Path $root 'dist' }
$tools = if ($Tools) { $Tools } else { Join-Path $env:TEMP 'patchcue-distribution' }
$keyFile = if ($KeyFile) { $KeyFile } else { Join-Path $env:LOCALAPPDATA 'PatchCue/build/release-key.dpapi' }
$assets = if ($Assets) { $Assets } else { Join-Path $PSScriptRoot 'obj\project.assets.json' }
$webviewPackage = if ($WebViewPackage) { $WebViewPackage } else { Join-Path $env:USERPROFILE '.nuget/packages/microsoft.web.webview2/1.0.3800.47' }
$tempBase = if ($TempRoot) { $TempRoot } else { [System.IO.Path]::GetTempPath() }
$work = Join-Path $tempBase ('patchcue-package-' + [guid]::NewGuid().ToString('N'))
$stage = Join-Path $work 'app'
$pythonZip = Join-Path $tools 'python-embed.zip'
$webview = Join-Path $tools 'MicrosoftEdgeWebview2Setup.exe'
$pythonUrl = 'https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip'
$pythonHash = '76F238F606250C87C6BEAC75DCCD35EE99070A13490555936ABB6CB64ECCE3D0'
$webviewUrl = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703'

function Get-ToolFile {
    param([string]$Path, [string]$Uri, [string]$Description)
    if (Test-Path -LiteralPath $Path) { return }
    if ($Offline) {
        throw ("Offline prerequisite missing: {0} at {1}. Cache the file there or run without -Offline. Source: {2}" -f $Description, $Path, $Uri)
    }
    Invoke-WebRequest -Uri $Uri -OutFile $Path -UseBasicParsing
}

# In offline mode report every missing prerequisite before touching the release
# key or creating any output directory. This makes the fail-fast diagnostic real
# on a clean host and keeps isolated test probes away from real signing state.
if ($Offline) {
    $offlinePrerequisites = @(
        @{ Description = 'Python 3.13.12 embeddable runtime'; Path = $pythonZip; Hint = "Cache it or run without -Offline. Source: $pythonUrl" },
        @{ Description = 'Microsoft Edge WebView2 bootstrapper'; Path = $webview; Hint = "Cache it or run without -Offline. Source: $webviewUrl" },
        @{ Description = 'NuGet restore assets'; Path = $assets; Hint = 'Restore once online or from a local package feed before using -Offline.' },
        @{ Description = 'NuGet package Microsoft.Web.WebView2 1.0.3800.47'; Path = $webviewPackage; Hint = 'Populate the NuGet cache once online before using -Offline.' }
    )
    foreach ($item in $offlinePrerequisites) {
        if (-not (Test-Path -LiteralPath $item.Path)) {
            throw ("Offline prerequisite missing: {0} at {1}. {2}" -f $item.Description, $item.Path, $item.Hint)
        }
    }
}

New-Item -ItemType Directory -Force -Path $output,$stage,$tools | Out-Null
$rsa = [Security.Cryptography.RSA]::Create(3072)
if ($InitializeSigningKey) {
    if (Test-Path -LiteralPath $keyFile) { throw 'The release key already exists.' }
    $keyDirectory = Split-Path -Parent $keyFile
    if ($keyDirectory) { New-Item -ItemType Directory -Force -Path $keyDirectory | Out-Null }
    $secret = [Convert]::ToBase64String($rsa.ExportPkcs8PrivateKey()) | ConvertTo-SecureString -AsPlainText -Force
    $secret | ConvertFrom-SecureString | Set-Content -LiteralPath $keyFile -Encoding ascii
}
if (-not (Test-Path -LiteralPath $keyFile)) { throw 'Initialize the release key once with -InitializeSigningKey.' }
$protectedKey = Get-Content -LiteralPath $keyFile | ConvertTo-SecureString
$encoded = [Net.NetworkCredential]::new('', $protectedKey).Password
$read = 0
$rsa.ImportPkcs8PrivateKey([Convert]::FromBase64String($encoded), [ref]$read)

# The Python embeddable runtime is pinned by SHA-256. The WebView2 bootstrapper
# comes from a moving Microsoft link, so it is verified by its Microsoft
# Authenticode signature instead. Both files can be cached under -Tools.
Get-ToolFile -Path $pythonZip -Uri $pythonUrl -Description 'Python 3.13.12 embeddable runtime'
if ((Get-FileHash -LiteralPath $pythonZip).Hash -ne $pythonHash) {
    throw 'The Python runtime does not match the expected SHA-256.'
}
Get-ToolFile -Path $webview -Uri $webviewUrl -Description 'Microsoft Edge WebView2 bootstrapper'
$signature = Get-AuthenticodeSignature -LiteralPath $webview
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation') {
    throw 'Invalid WebView2 bootstrapper signature.'
}

$publish = @($project, '-c', 'Release', '-r', 'win-x64', '--self-contained', 'true', '-o', $stage,
    '-p:DebugType=None', '-p:DebugSymbols=false', '-p:PublishSingleFile=true',
    '-p:EnableCompressionInSingleFile=true', '-p:IncludeNativeLibrariesForSelfExtract=true')
if ($Offline) {
    $publish += '--no-restore'
    if ($Assets) {
        $publish += "-p:ProjectAssetsFile=$([IO.Path]::GetFullPath($assets))"
    }
} else {
    $publish += @('--source', 'https://api.nuget.org/v3/index.json')
}
& $Sdk publish @publish
if ($LASTEXITCODE) { throw 'Desktop publish failed.' }
Get-ChildItem -LiteralPath $stage -Filter '*.xml' | Remove-Item
$python = Join-Path $stage 'python'
Expand-Archive -LiteralPath $pythonZip -DestinationPath $python
Set-Content -LiteralPath (Join-Path $python 'python313._pth') -Value @('python313.zip', '.', '..') -Encoding ascii
Copy-Item -LiteralPath (Join-Path $root 'patchcue') -Destination $stage -Recurse
Copy-Item -LiteralPath (Join-Path $root 'LICENSE') -Destination (Join-Path $stage 'Dawnfold-LICENSE.txt')
if (-not (Test-Path -LiteralPath (Join-Path $python 'LICENSE.txt'))) {
    throw 'The bundled Python runtime must include its license.'
}
Get-ChildItem -LiteralPath (Join-Path $stage 'patchcue') -Recurse -File -Filter '*.pyc' | Remove-Item
[IO.File]::WriteAllBytes((Join-Path $stage 'release.pub'), $rsa.ExportSubjectPublicKeyInfo())
if ($Repository) { Set-Content -LiteralPath (Join-Path $stage 'release-source.txt') -Value $Repository -Encoding ascii }
$licenses = Join-Path $stage 'licenses'
New-Item -ItemType Directory -Path $licenses | Out-Null
$sdkPath = Split-Path (Get-Command $Sdk).Source
$dotnetLicenses = New-Item -ItemType Directory -Path (Join-Path $licenses 'dotnet')
$webviewLicenses = New-Item -ItemType Directory -Path (Join-Path $licenses 'webview2')
Copy-Item -LiteralPath (Join-Path $sdkPath 'LICENSE.txt'),(Join-Path $sdkPath 'ThirdPartyNotices.txt') -Destination $dotnetLicenses.FullName
Copy-Item -LiteralPath (Join-Path $webviewPackage 'LICENSE.txt'),(Join-Path $webviewPackage 'NOTICE.txt') -Destination $webviewLicenses.FullName
& (Join-Path $python 'python.exe') -I -B -m patchcue sidebar --help
if ($LASTEXITCODE) { throw 'Bundled Python failed the startup check.' }
# Installer asset names switch from PatchCue to Dawnfold at 0.3.0, matching desktop/ReleasePolicy.cs.
$installerBaseName = if ([version]$version -ge [version]'0.3.0') {
    "Dawnfold-Setup-$version-x64"
} else {
    "PatchCue-Setup-$version-x64"
}
& $Compiler "/DVersion=$version" "/DStage=$stage" "/DOutput=$output" "/DBootstrapper=$webview" (Join-Path $PSScriptRoot 'PatchCue.iss')
if ($LASTEXITCODE) { throw 'Installer build failed.' }
$name = "$installerBaseName.exe"
$installer = Join-Path $output $name
$digest = (Get-FileHash -LiteralPath $installer).Hash
$payload = [Text.Encoding]::UTF8.GetBytes($name + [char]10 + $digest)
$signed = $rsa.SignData($payload, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
if (-not $rsa.VerifyData($payload, $signed, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)) {
    throw 'The release signature did not verify.'
}
[IO.File]::WriteAllBytes("$installer.sig", $signed)
$rsa.Dispose()

# The .sig file above is the release signature checked by desktop/Updates.cs.
# It is not an Authenticode signature: without a code-signing certificate the
# installer itself remains unsigned and Windows may show an unknown publisher
# or SmartScreen prompt. Report that state instead of implying it is signed.
$authenticode = Get-AuthenticodeSignature -LiteralPath $installer
if ($authenticode.Status -eq 'Valid' -and $authenticode.SignerCertificate) {
    Write-Output ("Authenticode signature: Valid ({0})" -f $authenticode.SignerCertificate.Subject)
} else {
    Write-Output ("Authenticode signature: {0}. The installer is unsigned; the .sig file is only the RSA release signature used by the in-app updater." -f $authenticode.Status)
    Write-Warning ("Installer {0} is not Authenticode-signed (status: {1})." -f $installer, $authenticode.Status)
}
Write-Output ("Offline prerequisites: target Windows 10 1809+ x64; Python and .NET are bundled; WebView2 Runtime must be present or the bundled bootstrapper needs internet. Build cache: {0}" -f $tools)
Write-Output ("Build paths: output={0}; key={1}; tools={2}; assets={3}; webviewPackage={4}" -f $output, $keyFile, $tools, $assets, $webviewPackage)
Get-Item -LiteralPath $installer | Select-Object FullName,Length
