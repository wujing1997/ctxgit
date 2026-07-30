[CmdletBinding()]
param(
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$CtxgitArgs
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$LauncherVersion = "2"
$PluginRoot = Split-Path -Parent $PSScriptRoot
$DescriptorPath = Join-Path $PluginRoot "runtime-bootstrap.json"
$StatusMode = $CtxgitArgs.Count -gt 0 -and $CtxgitArgs[0] -eq "--bootstrap-status"
$JsonMode = $CtxgitArgs -contains "--json"

function Write-BootstrapError {
    param(
        [Parameter(Mandatory = $true)][string]$Code,
        [Parameter(Mandatory = $true)][string]$Message
    )

    if ($StatusMode -and $JsonMode) {
        [ordered]@{
            ok = $false
            code = $Code
            message = $Message
            launcher_version = $LauncherVersion
            plugin_root = $PluginRoot
            descriptor_path = $DescriptorPath
        } | ConvertTo-Json -Depth 5
    }
    else {
        [Console]::Error.WriteLine("ctxgit-bootstrap[$Code]: $Message")
    }
    exit 70
}

function Get-Sha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Test-RuntimeFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][long]$ExpectedSize,
        [Parameter(Mandatory = $true)][string]$ExpectedSha256
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $item = Get-Item -LiteralPath $Path
    if ($item.Length -ne $ExpectedSize) {
        return $false
    }
    return (Get-Sha256 -Path $Path) -eq $ExpectedSha256
}

function Get-WindowsArchitecture {
    $value = $env:PROCESSOR_ARCHITEW6432
    if ([string]::IsNullOrWhiteSpace($value)) {
        $value = $env:PROCESSOR_ARCHITECTURE
    }
    if ($value -eq "AMD64") {
        return "x64"
    }
    return $value.ToLowerInvariant()
}

function Find-CtxgitRepositoryRoot {
    param([Parameter(Mandatory = $true)][string]$StartPath)

    $current = [System.IO.DirectoryInfo]::new($StartPath)
    while ($null -ne $current) {
        $pyproject = Join-Path $current.FullName "pyproject.toml"
        if (Test-Path -LiteralPath $pyproject -PathType Leaf) {
            $text = Get-Content -LiteralPath $pyproject -Raw
            if ($text -match '(?m)^name\s*=\s*["'']ctxgit["'']\s*$') {
                return $current.FullName
            }
        }
        $current = $current.Parent
    }
    return $null
}

function Resolve-RepositoryRuntime {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryRoot,
        [Parameter(Mandatory = $true)][string]$SourcePrefix
    )

    $exe = Join-Path $RepositoryRoot ".venv\Scripts\ctxgit.exe"
    if (Test-Path -LiteralPath $exe -PathType Leaf) {
        return [ordered]@{
            path = $exe
            prefix_args = @()
            source = "${SourcePrefix}-exe"
            runtime_version = "0.2.0"
            expected_sha256 = $null
            hash_verified = $null
        }
    }
    $python = Join-Path $RepositoryRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        return [ordered]@{
            path = $python
            prefix_args = @("-m", "ctxgit")
            source = "${SourcePrefix}-python"
            runtime_version = "0.2.0"
            expected_sha256 = $null
            hash_verified = $null
        }
    }
    Write-BootstrapError -Code "DEV_RUNTIME_MISSING" -Message (
        "Development plugin found at '{0}', but its .venv ctxgit runtime is missing." -f $RepositoryRoot
    )
}

function Find-MarketplaceDevelopmentPlugin {
    $versionDirectory = [System.IO.DirectoryInfo]::new($PluginRoot)
    $pluginDirectory = $versionDirectory.Parent
    if ($null -eq $pluginDirectory) {
        return $null
    }
    $marketplaceDirectory = $pluginDirectory.Parent
    if ($null -eq $marketplaceDirectory -or $marketplaceDirectory.Parent.Name -ne "cache") {
        return $null
    }
    $pluginsDirectory = $marketplaceDirectory.Parent.Parent
    if ($null -eq $pluginsDirectory -or $pluginsDirectory.Name -ne "plugins") {
        return $null
    }

    $configPath = Join-Path $pluginsDirectory.Parent.FullName "config.toml"
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        return $null
    }
    $sectionPattern = '^\s*\[marketplaces\.' + [regex]::Escape($marketplaceDirectory.Name) + '\]\s*$'
    $inMarketplace = $false
    $sourceType = $null
    $sourceRoot = $null
    foreach ($line in Get-Content -LiteralPath $configPath) {
        if ($line -match '^\s*\[.+\]\s*$') {
            if ($inMarketplace) {
                break
            }
            $inMarketplace = $line -match $sectionPattern
            continue
        }
        if (-not $inMarketplace) {
            continue
        }
        if ($line -match "^\s*source_type\s*=\s*'([^']+)'\s*(?:#.*)?$") {
            $sourceType = $Matches[1]
            continue
        }
        if ($line -match '^\s*source_type\s*=\s*"([^"]+)"\s*(?:#.*)?$') {
            $sourceType = $Matches[1]
            continue
        }
        if ($line -match "^\s*source\s*=\s*'([^']+)'\s*(?:#.*)?$") {
            $sourceRoot = $Matches[1]
            continue
        }
        if ($line -match '^\s*source\s*=\s*"([^"]+)"\s*(?:#.*)?$') {
            $sourceRoot = $Matches[1]
            continue
        }
    }
    if ($sourceType -ne "local" -or [string]::IsNullOrWhiteSpace($sourceRoot)) {
        return $null
    }
    if ($sourceRoot.StartsWith('\\?\')) {
        $sourceRoot = $sourceRoot.Substring(4)
    }

    $sourcePlugin = Join-Path $sourceRoot ("plugins\{0}" -f $pluginDirectory.Name)
    $sourceManifestPath = Join-Path $sourcePlugin ".codex-plugin\plugin.json"
    $cachedManifestPath = Join-Path $PluginRoot ".codex-plugin\plugin.json"
    if (-not (Test-Path -LiteralPath $sourceManifestPath -PathType Leaf)) {
        return $null
    }
    try {
        $sourceManifest = Get-Content -LiteralPath $sourceManifestPath -Raw | ConvertFrom-Json
        $cachedManifest = Get-Content -LiteralPath $cachedManifestPath -Raw | ConvertFrom-Json
    }
    catch {
        Write-BootstrapError -Code "DEV_SOURCE_MANIFEST_INVALID" -Message $_.Exception.Message
    }
    if (
        [string]$sourceManifest.name -ne [string]$cachedManifest.name -or
        [string]$sourceManifest.version -ne [string]$cachedManifest.version
    ) {
        Write-BootstrapError -Code "DEV_SOURCE_VERSION_MISMATCH" -Message (
            "Cached plugin {0}@{1} does not match marketplace source {2}@{3}." -f
            $cachedManifest.name, $cachedManifest.version,
            $sourceManifest.name, $sourceManifest.version
        )
    }
    return $sourcePlugin
}

function Find-DevelopmentRuntime {
    $repositoryRoot = Find-CtxgitRepositoryRoot -StartPath $PluginRoot
    if ($null -ne $repositoryRoot) {
        return Resolve-RepositoryRuntime -RepositoryRoot $repositoryRoot -SourcePrefix "repo-venv"
    }

    $sourcePlugin = Find-MarketplaceDevelopmentPlugin
    if ($null -ne $sourcePlugin) {
        $repositoryRoot = Find-CtxgitRepositoryRoot -StartPath $sourcePlugin
        if ($null -eq $repositoryRoot) {
            Write-BootstrapError -Code "DEV_SOURCE_REPOSITORY_MISSING" -Message (
                "Local marketplace plugin '{0}' is not inside a ctxgit repository." -f $sourcePlugin
            )
        }
        return Resolve-RepositoryRuntime -RepositoryRoot $repositoryRoot -SourcePrefix "marketplace-repo-venv"
    }

    Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_MISSING" -Message (
        "Installed plugin has no runtime-bootstrap.json and no matching local marketplace repository."
    )
}

function Read-ReleaseDescriptor {
    try {
        $descriptor = Get-Content -LiteralPath $DescriptorPath -Raw | ConvertFrom-Json
    }
    catch {
        Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_INVALID" -Message $_.Exception.Message
    }

    $required = @(
        "schema_version", "plugin_version", "runtime_version", "platform",
        "architecture", "asset_url", "asset_size", "sha256"
    )
    foreach ($name in $required) {
        if ($null -eq $descriptor.$name -or [string]::IsNullOrWhiteSpace([string]$descriptor.$name)) {
            Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_INVALID" -Message "Missing field: $name"
        }
    }
    if ([int]$descriptor.schema_version -ne 1) {
        Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_UNSUPPORTED" -Message "Unsupported schema version."
    }
    if ($descriptor.platform -ne "windows" -or $descriptor.architecture -ne "x64") {
        Write-BootstrapError -Code "RUNTIME_PLATFORM_UNSUPPORTED" -Message "Only windows-x64 is supported."
    }
    if ((Get-WindowsArchitecture) -ne "x64") {
        Write-BootstrapError -Code "HOST_ARCHITECTURE_UNSUPPORTED" -Message "This release requires Windows x64."
    }
    if ([string]$descriptor.runtime_version -notmatch '^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$') {
        Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_INVALID" -Message "Invalid runtime_version."
    }
    $pluginManifestPath = Join-Path $PluginRoot ".codex-plugin\plugin.json"
    try {
        $pluginManifest = Get-Content -LiteralPath $pluginManifestPath -Raw | ConvertFrom-Json
        $pluginBaseVersion = ([string]$pluginManifest.version -split '\+', 2)[0]
    }
    catch {
        Write-BootstrapError -Code "PLUGIN_MANIFEST_INVALID" -Message $_.Exception.Message
    }
    if ($pluginBaseVersion -ne [string]$descriptor.plugin_version -or
        $pluginBaseVersion -ne [string]$descriptor.runtime_version) {
        Write-BootstrapError -Code "RUNTIME_VERSION_MISMATCH" -Message (
            "Plugin version {0} does not match runtime {1}." -f $pluginBaseVersion, $descriptor.runtime_version
        )
    }
    $expectedUrl = "https://github.com/wujing1997/ctxgit/releases/download/v{0}/ctxgit-{0}-windows-x64.exe" -f $descriptor.runtime_version
    $testUrlAllowed = (
        $env:CTXGIT_BOOTSTRAP_TEST -eq "1" -and
        [string]$descriptor.asset_url -match '^http://127\.0\.0\.1:\d+/[^/]+$'
    )
    if ([string]$descriptor.asset_url -ne $expectedUrl -and -not $testUrlAllowed) {
        Write-BootstrapError -Code "RUNTIME_URL_REJECTED" -Message "Runtime URL is not the pinned ctxgit release asset."
    }
    $sha256 = ([string]$descriptor.sha256).ToLowerInvariant()
    if ($sha256 -notmatch '^[0-9a-f]{64}$' -or [long]$descriptor.asset_size -le 0) {
        Write-BootstrapError -Code "RUNTIME_DESCRIPTOR_INVALID" -Message "Invalid runtime size or SHA-256."
    }
    return $descriptor
}

function Get-RuntimeHome {
    if (-not [string]::IsNullOrWhiteSpace($env:CTXGIT_RUNTIME_HOME)) {
        return [System.IO.Path]::GetFullPath($env:CTXGIT_RUNTIME_HOME)
    }
    $local = $env:LOCALAPPDATA
    if ([string]::IsNullOrWhiteSpace($local)) {
        $local = [Environment]::GetFolderPath("LocalApplicationData")
    }
    if ([string]::IsNullOrWhiteSpace($local)) {
        Write-BootstrapError -Code "RUNTIME_HOME_UNAVAILABLE" -Message "LOCALAPPDATA is unavailable."
    }
    return Join-Path $local "ctxgit\runtimes"
}

function Resolve-ReleaseRuntime {
    $descriptor = Read-ReleaseDescriptor
    $runtimeDirectory = Join-Path (Get-RuntimeHome) ("{0}\windows-x64" -f $descriptor.runtime_version)
    $runtimePath = Join-Path $runtimeDirectory "ctxgit.exe"
    $expectedSize = [long]$descriptor.asset_size
    $expectedSha256 = ([string]$descriptor.sha256).ToLowerInvariant()

    if (Test-RuntimeFile -Path $runtimePath -ExpectedSize $expectedSize -ExpectedSha256 $expectedSha256) {
        return [ordered]@{
            path = $runtimePath
            prefix_args = @()
            source = "managed-cache"
            runtime_version = [string]$descriptor.runtime_version
            expected_sha256 = $expectedSha256
            hash_verified = $true
        }
    }

    New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null
    $lockPath = Join-Path $runtimeDirectory ".download.lock"
    $lockStream = $null
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    while ($null -eq $lockStream -and [DateTime]::UtcNow -lt $deadline) {
        try {
            $lockStream = [System.IO.File]::Open(
                $lockPath,
                [System.IO.FileMode]::OpenOrCreate,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::None
            )
        }
        catch [System.IO.IOException] {
            if (Test-RuntimeFile -Path $runtimePath -ExpectedSize $expectedSize -ExpectedSha256 $expectedSha256) {
                return [ordered]@{
                    path = $runtimePath
                    prefix_args = @()
                    source = "managed-cache"
                    runtime_version = [string]$descriptor.runtime_version
                    expected_sha256 = $expectedSha256
                    hash_verified = $true
                }
            }
            Start-Sleep -Milliseconds 200
        }
    }
    if ($null -eq $lockStream) {
        Write-BootstrapError -Code "RUNTIME_LOCK_TIMEOUT" -Message "Timed out waiting for another ctxgit download."
    }

    $partialPath = Join-Path $runtimeDirectory ("ctxgit.exe.partial.{0}.{1}" -f $PID, [Guid]::NewGuid().ToString("N"))
    try {
        if (Test-RuntimeFile -Path $runtimePath -ExpectedSize $expectedSize -ExpectedSha256 $expectedSha256) {
            return [ordered]@{
                path = $runtimePath
                prefix_args = @()
                source = "managed-cache"
                runtime_version = [string]$descriptor.runtime_version
                expected_sha256 = $expectedSha256
                hash_verified = $true
            }
        }
        if (Test-Path -LiteralPath $runtimePath) {
            $quarantine = "{0}.corrupt.{1}.{2}" -f $runtimePath, [DateTime]::UtcNow.ToString("yyyyMMddHHmmss"), $PID
            Move-Item -LiteralPath $runtimePath -Destination $quarantine
        }
        [Console]::Error.WriteLine("ctxgit-bootstrap: downloading ctxgit {0} for Windows x64" -f $descriptor.runtime_version)
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri ([string]$descriptor.asset_url) -OutFile $partialPath -TimeoutSec 100
        if (-not (Test-RuntimeFile -Path $partialPath -ExpectedSize $expectedSize -ExpectedSha256 $expectedSha256)) {
            Write-BootstrapError -Code "RUNTIME_INTEGRITY_FAILED" -Message "Downloaded runtime failed size or SHA-256 validation."
        }
        Move-Item -LiteralPath $partialPath -Destination $runtimePath
    }
    catch {
        if (Test-Path -LiteralPath $partialPath) {
            Remove-Item -LiteralPath $partialPath -Force -ErrorAction SilentlyContinue
        }
        if ($_.Exception.Message -like "ctxgit-bootstrap*") {
            throw
        }
        Write-BootstrapError -Code "RUNTIME_DOWNLOAD_FAILED" -Message $_.Exception.Message
    }
    finally {
        if ($null -ne $lockStream) {
            $lockStream.Dispose()
        }
    }

    return [ordered]@{
        path = $runtimePath
        prefix_args = @()
        source = "managed-cache"
        runtime_version = [string]$descriptor.runtime_version
        expected_sha256 = $expectedSha256
        hash_verified = $true
    }
}

function Resolve-CtxgitRuntime {
    if (Test-Path -LiteralPath $DescriptorPath -PathType Leaf) {
        return Resolve-ReleaseRuntime
    }
    return Find-DevelopmentRuntime
}

try {
    $runtime = Resolve-CtxgitRuntime
    if ($StatusMode) {
        [ordered]@{
            ok = $true
            code = "OK"
            launcher_version = $LauncherVersion
            plugin_root = $PluginRoot
            descriptor_path = if (Test-Path -LiteralPath $DescriptorPath) { $DescriptorPath } else { $null }
            runtime_source = $runtime.source
            runtime_path = $runtime.path
            runtime_version = $runtime.runtime_version
            expected_sha256 = $runtime.expected_sha256
            hash_verified = $runtime.hash_verified
        } | ConvertTo-Json -Depth 5
        exit 0
    }

    $env:CTXGIT_LAUNCHER_VERSION = $LauncherVersion
    $env:CTXGIT_PLUGIN_ROOT = $PluginRoot
    $env:CTXGIT_RUNTIME_PATH = $runtime.path
    $env:CTXGIT_RUNTIME_SOURCE = $runtime.source
    $env:CTXGIT_EXPECTED_VERSION = $runtime.runtime_version
    if ($null -ne $runtime.expected_sha256) {
        $env:CTXGIT_EXPECTED_SHA256 = $runtime.expected_sha256
    }
    if ($runtime.hash_verified -eq $true) {
        $env:CTXGIT_HASH_VERIFIED = "1"
    }

    $arguments = @($runtime.prefix_args) + @($CtxgitArgs)
    & $runtime.path @arguments
    exit $LASTEXITCODE
}
catch {
    Write-BootstrapError -Code "RUNTIME_RESOLUTION_FAILED" -Message $_.Exception.Message
}
