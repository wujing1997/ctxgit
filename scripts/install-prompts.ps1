[CmdletBinding()]
param(
    [string]$CodexHome
)

$ErrorActionPreference = "Stop"
if (-not $CodexHome) {
    if ($env:CODEX_HOME) {
        $CodexHome = $env:CODEX_HOME
    }
    else {
        $CodexHome = Join-Path ([Environment]::GetFolderPath("UserProfile")) ".codex"
    }
}

$source = Join-Path (Split-Path -Parent $PSScriptRoot) "prompts"
$destination = Join-Path $CodexHome "prompts"
New-Item -ItemType Directory -Force -Path $destination | Out-Null
Copy-Item -LiteralPath (Join-Path $source "merge.md") -Destination $destination -Force
Copy-Item -LiteralPath (Join-Path $source "context.md") -Destination $destination -Force
Write-Host "Installed /prompts:merge and /prompts:context into $destination"
