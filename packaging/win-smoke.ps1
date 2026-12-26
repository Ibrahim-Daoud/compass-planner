<#
.SYNOPSIS
  Installs a built Compass-Setup exe, starts the app, checks that it answers, and uninstalls it.
.DESCRIPTION
  Meant for a GitHub runner or a PC without Compass: it refuses to run over an existing installation, and it keeps
  the app's data in a temporary folder.
.PARAMETER Setup
  The installer to try. Default: the one in dist\.
#>
param([string]$Setup = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Setup) {
    $Setup = Get-ChildItem (Join-Path $root "dist") -Filter "Compass-Setup-*.exe" -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $Setup -or -not (Test-Path $Setup)) { throw "No installer: build it with packaging\build.ps1" }

$dir = Join-Path $env:LOCALAPPDATA "Programs\Compass"
$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) "Compass.lnk"
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{E3F80B04-468D-4CF2-8B58-0A7EB1813354}_is1"
$silent = "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"

function Assert-That($ok, $what) {
    if (-not $ok) { throw "FAIL: $what" }
    Write-Host "ok  $what"
}

# Waits up to 30 seconds for the block to give something true. An error counts as "not yet".
function Wait-Until([scriptblock]$Test) {
    foreach ($i in 1..60) {
        try { $value = & $Test } catch { $value = $null }
        if ($value) { return $value }
        Start-Sleep -Milliseconds 500
    }
    return $null
}

Assert-That (-not ((Test-Path $dir) -or (Test-Path $lnk) -or (Test-Path $key))) "no Compass is installed here"

$data = Join-Path ([IO.Path]::GetTempPath()) ("compass-smoke-" + [guid]::NewGuid().ToString("N"))
$oldHome = $env:COMPASS_HOME
$env:COMPASS_HOME = $data
try {
    $install = Start-Process $Setup -ArgumentList ($silent + "/CURRENTUSER") -Wait -PassThru
    Assert-That ($install.ExitCode -eq 0) "the installer finishes"
    Assert-That ((Test-Path "$dir\Compass.exe") -and (Test-Path $lnk) -and (Test-Path $key)) "program, Start menu shortcut and uninstall entry are there"

    Start-Process (New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath -ArgumentList "--background"
    $port = Wait-Until { Get-Content "$data\compass.port" -ErrorAction Stop }
    Assert-That $port "the app starts from its shortcut and records its port"
    $url = "http://127.0.0.1:$port"
    Assert-That (Wait-Until { (Invoke-RestMethod "$url/api/health" -TimeoutSec 5).ok }) "health check answers on port $port"
    $page = Invoke-WebRequest "$url/" -UseBasicParsing -TimeoutSec 10
    Assert-That (($page.StatusCode -eq 200) -and ($page.Content -match "Compass")) "the page is served"
    $script = Invoke-WebRequest "$url/js/app.js" -UseBasicParsing -TimeoutSec 10
    Assert-That ($script.StatusCode -eq 200) "the page's scripts are packaged"
    Assert-That (Invoke-RestMethod "$url/api/bootstrap" -TimeoutSec 20) "a new database is created and read"
}
finally {
    if (Test-Path "$dir\unins000.exe") {
        Start-Process "$dir\unins000.exe" -ArgumentList $silent -Wait
    }
    $env:COMPASS_HOME = $oldHome
}

Assert-That (Wait-Until { -not ((Test-Path "$dir\Compass.exe") -or (Test-Path $lnk) -or (Test-Path $key)) }) "the uninstaller removes program, shortcut and entry"
Assert-That (Test-Path "$data\compass.db") "your data is kept after uninstalling"
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "PASS: $Setup"
