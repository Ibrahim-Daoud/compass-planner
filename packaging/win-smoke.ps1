<#
.SYNOPSIS
  Installs a built Compass-Setup exe, starts the app, checks that it answers, and uninstalls it.
.DESCRIPTION
  Meant for a GitHub runner or a PC without Compass: it refuses to run over an existing installation or beside
  existing Compass data or a Compass desktop shortcut, and it keeps the app's data in a temporary folder. On a GitHub runner only, it also saves a
  dummy Moodle key to see that uninstalling leaves it.
.PARAMETER Setup
  The installer to try. Default: the newest one in dist\.
#>
param([string]$Setup = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Setup) {
    $Setup = Get-ChildItem (Join-Path $root "dist") -Filter "Compass-Setup-*.exe" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $Setup -or -not (Test-Path $Setup)) { throw "No installer: build it with packaging\build.ps1" }

$dir = Join-Path $env:LOCALAPPDATA "Programs\Compass"
$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) "Compass.lnk"
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{E3F80B04-468D-4CF2-8B58-0A7EB1813354}_is1"
$allUsersKey = $key -replace "^HKCU:", "HKLM:"
$used = (Join-Path $env:LOCALAPPDATA "Compass\compass.db"), (Join-Path $env:USERPROFILE ".compass\compass.db")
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

Assert-That (-not ((Test-Path $dir) -or (Test-Path $lnk) -or (Test-Path $key) -or (Test-Path $allUsersKey))) "no Compass is installed here"
Assert-That (-not ($used | Where-Object { Test-Path $_ })) "no Compass data is here (this PC does not use Compass)"
$desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) "Compass.lnk"
Assert-That (-not (Test-Path $desktop)) "no Compass shortcut is on the desktop"

# A dummy entry, and only on a throwaway runner: on a real PC this name holds the user's own Moodle key.
$dummyKey = $false
if ($env:GITHUB_ACTIONS -eq "true") {
    Assert-That (-not (cmdkey /list | Select-String -SimpleMatch "Compass/Moodle")) "no saved Moodle key is here"
    cmdkey /generic:Compass/Moodle /user:Compass /pass:smoke-dummy | Out-Null
    $dummyKey = $true
}

$data = Join-Path ([IO.Path]::GetTempPath()) ("compass-smoke-" + [guid]::NewGuid().ToString("N"))
$oldHome = $env:COMPASS_HOME
$env:COMPASS_HOME = $data
try {
    Set-Content $desktop "another copy's shortcut"      # the desktop-icon task must leave it alone
    $theirs = (Get-FileHash $desktop).Hash
    $install = Start-Process $Setup -ArgumentList ($silent + "/CURRENTUSER" + "/TASKS=desktopicon") -Wait -PassThru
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

    Set-Content "$dir\_internal\stale-from-old-version.txt" "stale"
    $upgrade = Start-Process $Setup -ArgumentList ($silent + "/CURRENTUSER") -Wait -PassThru
    Assert-That ($upgrade.ExitCode -eq 0) "installing again over the running app finishes"
    Assert-That (-not (Get-Process Compass -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "$dir\Compass.exe" })) "the running app was closed first"
    Assert-That (Test-Path "$data\compass.db") "your data is kept when upgrading"
    Assert-That (-not (Test-Path "$dir\_internal\stale-from-old-version.txt")) "files of the old version are cleared"
    Assert-That (Test-Path "$dir\_internal\web\index.html") "and the new ones are in place"
    $second = Join-Path (Split-Path -Parent $lnk) "Compass (installed).lnk"
    Assert-That (-not (Test-Path $second)) "and the Start menu shortcut is still the only one"

    # A Compass that does not close: hold its instance name, as a running one does.
    $held = New-Object Threading.Mutex($false, "Local\CompassApp")
    try {
        Set-Content "$dir\_internal\must-survive.txt" "kept"      # an install that went ahead would clear this
        $blocked = Start-Process $Setup -ArgumentList ($silent + "/CURRENTUSER") -Wait -PassThru
        Assert-That ($blocked.ExitCode -eq 7) "the installer stops while Compass is still running"
        Assert-That (Test-Path "$dir\_internal\must-survive.txt") "and leaves the program alone"
        Start-Process "$dir\unins000.exe" -ArgumentList $silent -Wait
        Start-Sleep -Seconds 5
        Assert-That ((Test-Path "$dir\Compass.exe") -and (Test-Path $key)) "the uninstaller stops too"
    }
    finally { $held.Dispose() }
}
finally {
    if (Test-Path "$dir\unins000.exe") {
        Start-Process "$dir\unins000.exe" -ArgumentList $silent -Wait
    }
    $env:COMPASS_HOME = $oldHome
}

Assert-That (Wait-Until { -not ((Test-Path "$dir\Compass.exe") -or (Test-Path $lnk) -or (Test-Path $key)) }) "the uninstaller removes program, shortcut and entry"
Assert-That (Test-Path "$data\compass.db") "your data is kept after uninstalling"
Assert-That ((Test-Path $desktop) -and ((Get-FileHash $desktop).Hash -eq $theirs)) "a desktop shortcut that was there is untouched"
Remove-Item $desktop
if ($dummyKey) {
    Assert-That (cmdkey /list | Select-String -SimpleMatch "Compass/Moodle") "a silent uninstall keeps the saved Moodle key"
    cmdkey /delete:Compass/Moodle | Out-Null
}
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "PASS: $Setup"
