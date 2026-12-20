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
$version = (Get-Item -LiteralPath ./dist/RAGDB/RAGDB.exe).VersionInfo.ProductVersion.Trim()
$filename = "RAGDB-$version-windows-x64-setup.exe"
$installer = Get-Item -LiteralPath (Join-Path ./dist $filename)
# Inno Setup pads its textual version resource with trailing spaces.
if (-not $version -or $installer.VersionInfo.ProductVersion.Trim() -ne $version) {
    throw 'Installer and desktop versions do not match'
}
Get-FileHash -LiteralPath $installer.FullName -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLowerInvariant())  $filename" } |
    Set-Content ./dist/SHA256SUMS.txt -Encoding ascii
