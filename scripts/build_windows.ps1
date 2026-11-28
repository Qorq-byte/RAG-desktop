param(
    [string]$InnoCompiler = "$PSScriptRoot/../.data/tools/inno/ISCC.exe",
    [string]$EnvironmentPath = "$PSScriptRoot/../.venv"
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$EnvironmentPath = [System.IO.Path]::GetFullPath($EnvironmentPath)
$env:UV_PROJECT_ENVIRONMENT = $EnvironmentPath
# Native tools report progress on stderr, which PowerShell 5.1 promotes to a
# terminating error under 'Stop'. Run them with 'Continue' and check exit codes.
$ErrorActionPreference = 'Continue'
uv sync --frozen
if ($LASTEXITCODE -ne 0) { throw 'Dependency sync failed' }
# Do not let unrelated tools on PATH supply incompatible native libraries.
$env:PATH = (Join-Path $EnvironmentPath 'Scripts') + ';' + (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
& (Join-Path $EnvironmentPath 'Scripts/python.exe') -m PyInstaller packaging/windows.spec --noconfirm
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed' }
& ./dist/RAGDB/RAGDB-CLI.exe --self-test
if ($LASTEXITCODE -ne 0) { throw 'Frozen package integration check failed' }
& $InnoCompiler packaging/installer.iss
if ($LASTEXITCODE -ne 0) { throw 'Installer build failed' }
$ErrorActionPreference = 'Stop'
Get-FileHash ./dist/RAGDB-0.3.0-windows-x64-setup.exe -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLower())  RAGDB-0.3.0-windows-x64-setup.exe" } |
    Set-Content ./dist/SHA256SUMS.txt -Encoding ascii
