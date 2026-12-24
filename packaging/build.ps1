<#
.SYNOPSIS
  Builds Compass: PyInstaller one-folder app, then the Inno Setup installer.
.DESCRIPTION
  Output: dist\Compass-Setup-<version>.exe and dist\Compass-Setup-<version>.exe.sha256
  The version comes from VERSION in app\__init__.py.
.PARAMETER Python
  Python that has PyInstaller installed. Default: the Compass build venv if it exists, else "python".
.PARAMETER Iscc
  Path to ISCC.exe (Inno Setup 6). Default: searched in the usual per-user and Program Files folders.
#>
param(
    [string]$Python = (Join-Path $env:USERPROFILE "Projects\.venvs\compass-build\Scripts\python.exe"),
    [string]$Iscc = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path $Python)) {
    $found = Get-Command $Python -ErrorAction SilentlyContinue
    if ($found) { $Python = $found.Source }
    else {
        $found = Get-Command python -ErrorAction SilentlyContinue
        if (-not $found) { throw "Python not found. Pass -Python <path to a python with pyinstaller>." }
        $Python = $found.Source
    }
}

if (-not $Iscc) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    $Iscc = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $Iscc) {
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) { $Iscc = $cmd.Source }
    }
}
if (-not $Iscc -or -not (Test-Path $Iscc)) { throw "ISCC.exe (Inno Setup 6) not found. Install it or pass -Iscc <path>." }

$initText = Get-Content (Join-Path $root "app\__init__.py") -Raw
if ($initText -notmatch 'VERSION\s*=\s*"([^"]+)"') { throw "Could not read VERSION from app\__init__.py" }
$version = $Matches[1]
Write-Host "Building Compass $version"

& $Python -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) { throw "PyInstaller is not installed for $Python (pip install pyinstaller)." }

& $Python -m PyInstaller --noconfirm --clean --distpath (Join-Path $root "dist") --workpath (Join-Path $root "build") (Join-Path $root "packaging\compass.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
if (-not (Test-Path (Join-Path $root "dist\Compass\Compass.exe"))) { throw "dist\Compass\Compass.exe was not produced" }

& $Iscc "/DAppVersion=$version" (Join-Path $root "packaging\compass.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

$setup = Join-Path $root "dist\Compass-Setup-$version.exe"
if (-not (Test-Path $setup)) { throw "$setup was not produced" }
$hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
Set-Content -Path "$setup.sha256" -Value "$hash *Compass-Setup-$version.exe" -Encoding ascii
$size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Host "Done: $setup ($size MB)"
Write-Host "SHA256: $hash"
