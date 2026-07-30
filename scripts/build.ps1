[CmdletBinding()]
param(
    [string]$Python,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$versionFile = Join-Path $repoRoot "src\ctxgit\__init__.py"

if ([string]::IsNullOrWhiteSpace($Python)) {
    $venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
        $Python = $venvPython
    }
    else {
        $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $pythonCommand) {
            throw "Python was not found. Pass -Python or create .venv."
        }
        $Python = $pythonCommand.Source
    }
}

$versionText = Get-Content -LiteralPath $versionFile -Raw
$versionMatch = [regex]::Match($versionText, '__version__\s*=\s*"([^"]+)"')
if (-not $versionMatch.Success) {
    throw "Could not read ctxgit version from $versionFile"
}
$version = $versionMatch.Groups[1].Value
$artifactName = "ctxgit-$version-windows-x64"

Push-Location $repoRoot
try {
    if (-not $SkipTests) {
        & $Python -m unittest discover -s tests -v
        if ($LASTEXITCODE -ne 0) { throw "Unit tests failed." }
    }

    & $Python -m pip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) { throw "Build dependencies could not be installed." }

    & $Python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --name $artifactName `
        --paths src `
        "scripts\ctxgit_entry.py"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

    [Console]::Out.WriteLine("Built $repoRoot\dist\$artifactName.exe")
}
finally {
    Pop-Location
}
