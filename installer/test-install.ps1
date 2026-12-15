# Tests a Nexus Windows installer on a CI machine: installs it silently for the current user,
# checks the program, its CPU type, the Start Menu shortcut and the Settings > Apps entry,
# installs it again (an update in place), then uninstalls and checks that the program is gone
# and the vault folder was left alone. Used by .github/workflows/release.yml.
param([Parameter(Mandatory = $true)][string]$Setup)
$ErrorActionPreference = "Stop"

$appId = "{74B0D162-1301-47FD-95DD-2D303C4E93F5}_is1"
$dir = Join-Path $env:LOCALAPPDATA "Programs\Nexus"
$exe = Join-Path $dir "Nexus.exe"
$lnk = Join-Path ([Environment]::GetFolderPath("Programs")) "Nexus.lnk"
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$appId"
$wantArch = if ($Setup -match "ARM64") { 0xAA64 } else { 0x8664 }

function Fail($msg) { Write-Host "FAILED: $msg"; exit 1 }
function Install() {
    $p = Start-Process -FilePath $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER" -Wait -PassThru
    if ($p.ExitCode -ne 0) { Fail "installer exit code $($p.ExitCode)" }
}

# a stand-in vault, which uninstalling must not touch
$vaultDir = Join-Path $env:APPDATA "Nexus"
New-Item -ItemType Directory -Force $vaultDir | Out-Null
Set-Content (Join-Path $vaultDir "vault.rvault") "test vault"

Write-Host "Installing $Setup"
Install
if (-not (Test-Path $exe)) { Fail "Nexus.exe not installed at $exe" }
if (-not (Test-Path $lnk)) { Fail "Start Menu shortcut missing ($lnk)" }
if (-not (Test-Path $key)) { Fail "no Settings > Apps entry ($key)" }
$entry = Get-ItemProperty $key
Write-Host "Installed: $($entry.DisplayName) $($entry.DisplayVersion) in $($entry.InstallLocation)"

# the exe's CPU type, from its PE header
$bytes = [IO.File]::ReadAllBytes($exe)
$pe = [BitConverter]::ToInt32($bytes, 0x3C)
$machine = [BitConverter]::ToUInt16($bytes, $pe + 4)
if ($machine -ne $wantArch) { Fail ("Nexus.exe is for machine type 0x{0:X4}, expected 0x{1:X4}" -f $machine, $wantArch) }
Write-Host ("CPU type OK (0x{0:X4})" -f $machine)

$target = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath
if ($target -ne $exe) { Fail "shortcut points to $target" }

Write-Host "Installing again (update in place)"
Install
if (-not (Test-Path $exe)) { Fail "Nexus.exe missing after reinstall" }

Write-Host "Uninstalling"
$uninst = Join-Path $dir "unins000.exe"
if (-not (Test-Path $uninst)) { Fail "uninstaller missing" }
Start-Process -FilePath $uninst -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait
# the uninstaller finishes from a copy in %TEMP%, so wait for the files to go
for ($i = 0; $i -lt 60 -and ((Test-Path $exe) -or (Test-Path $key)); $i++) { Start-Sleep 1 }
if (Test-Path $exe) { Fail "Nexus.exe still there after uninstall" }
if (Test-Path $key) { Fail "Settings > Apps entry still there after uninstall" }
if (Test-Path $lnk) { Fail "Start Menu shortcut still there after uninstall" }
if (-not (Test-Path (Join-Path $vaultDir "vault.rvault"))) { Fail "uninstalling removed the vault folder" }

Write-Host "Installer test passed"
