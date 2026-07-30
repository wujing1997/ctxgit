[CmdletBinding()]
param(
    [string]$Python,
    [string]$Version,
    [string]$OutputDirectory,
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $repoRoot "dist"
}
$distRoot = [System.IO.Path]::GetFullPath($OutputDirectory)
$stageRoot = [System.IO.Path]::GetFullPath((Join-Path $distRoot "release-staging"))

if (-not $stageRoot.StartsWith($distRoot + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Release staging directory escaped dist: $stageRoot"
}

$versionText = Get-Content -LiteralPath (Join-Path $repoRoot "src\ctxgit\__init__.py") -Raw
$versionMatch = [regex]::Match($versionText, '__version__\s*=\s*"([^"]+)"')
if (-not $versionMatch.Success) {
    throw "Could not read ctxgit version."
}
$sourceVersion = $versionMatch.Groups[1].Value
if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = $sourceVersion
}
if ($Version -ne $sourceVersion) {
    throw "Requested release $Version does not match source version $sourceVersion."
}

if (-not $SkipBuild) {
    if ($distRoot -ne [System.IO.Path]::GetFullPath((Join-Path $repoRoot "dist"))) {
        throw "A custom OutputDirectory can only be used with -SkipBuild."
    }
    & (Join-Path $PSScriptRoot "build.ps1") -Python $Python -SkipTests
    if ($LASTEXITCODE -ne 0) { throw "Runtime build failed." }
}

$exeName = "ctxgit-$Version-windows-x64.exe"
$exePath = Join-Path $distRoot $exeName
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw "Runtime artifact is missing: $exePath"
}
$exeItem = Get-Item -LiteralPath $exePath
$exeSha256 = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash.ToLowerInvariant()

if (Test-Path -LiteralPath $stageRoot) {
    Remove-Item -LiteralPath $stageRoot -Recurse -Force
}
$pluginStage = Join-Path $stageRoot "plugins\codex-thread-context"
$marketplaceStage = Join-Path $stageRoot ".agents\plugins"
New-Item -ItemType Directory -Path $pluginStage -Force | Out-Null
New-Item -ItemType Directory -Path $marketplaceStage -Force | Out-Null

Copy-Item -Path (Join-Path $repoRoot "plugins\codex-thread-context\*") -Destination $pluginStage -Recurse -Force
Copy-Item -LiteralPath (Join-Path $repoRoot ".agents\plugins\marketplace.json") -Destination $marketplaceStage -Force

$pluginManifestPath = Join-Path $pluginStage ".codex-plugin\plugin.json"
$pluginManifest = Get-Content -LiteralPath $pluginManifestPath -Raw | ConvertFrom-Json
$pluginManifest.version = $Version
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$pluginManifestJson = ($pluginManifest | ConvertTo-Json -Depth 10) + [Environment]::NewLine
[System.IO.File]::WriteAllText($pluginManifestPath, $pluginManifestJson, $utf8NoBom)

$descriptor = [ordered]@{
    schema_version = 1
    plugin_version = $Version
    runtime_version = $Version
    platform = "windows"
    architecture = "x64"
    asset_url = "https://github.com/wujing1997/ctxgit/releases/download/v$Version/$exeName"
    asset_size = $exeItem.Length
    sha256 = $exeSha256
}
$descriptorJson = ($descriptor | ConvertTo-Json -Depth 5) + [Environment]::NewLine
[System.IO.File]::WriteAllText(
    (Join-Path $pluginStage "runtime-bootstrap.json"),
    $descriptorJson,
    $utf8NoBom
)

$zipName = "codex-thread-context-$Version.zip"
$zipPath = Join-Path $distRoot $zipName
if (Test-Path -LiteralPath $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $stageRoot,
    $zipPath,
    [System.IO.Compression.CompressionLevel]::Optimal,
    $false
)

$zipSha256 = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$checksumsPath = Join-Path $distRoot "SHA256SUMS.txt"
@(
    "$exeSha256  $exeName",
    "$zipSha256  $zipName"
) | Set-Content -LiteralPath $checksumsPath -Encoding ASCII

[ordered]@{
    version = $Version
    runtime = $exePath
    runtime_size = $exeItem.Length
    runtime_sha256 = $exeSha256
    plugin_zip = $zipPath
    plugin_zip_sha256 = $zipSha256
    checksums = $checksumsPath
} | ConvertTo-Json -Depth 5
