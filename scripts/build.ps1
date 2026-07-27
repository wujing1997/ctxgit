[CmdletBinding()]
param(
    [string]$Python = "py"
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    & $Python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw "Unit tests failed." }

    & $Python -m pip install -e ".[mcp]" "pyinstaller>=6.14,<7"
    if ($LASTEXITCODE -ne 0) { throw "Build dependencies could not be installed." }

    & $Python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --name ctxgit `
        --paths src `
        --collect-all mcp `
        "scripts\ctxgit_entry.py"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

    Write-Host "Built $repoRoot\dist\ctxgit.exe"
}
finally {
    Pop-Location
}
