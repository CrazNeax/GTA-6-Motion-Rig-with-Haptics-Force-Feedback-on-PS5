# Puts a desktop icon that opens the launcher window for this PC's role.
#   Capture PC:  powershell -ExecutionPolicy Bypass -File launcher\make_shortcut.ps1 -Role motion
#   Rig PC:        powershell -ExecutionPolicy Bypass -File launcher\make_shortcut.ps1 -Role bridge
#   Filming icon:  ... -Role motion -Profile day3_first_motion   (uses filming\<profile>.json)
# Run it again if the repo folder or Python moves.
param(
    [Parameter(Mandatory = $true)][ValidateSet('motion', 'bridge')][string]$Role,
    [ValidatePattern('^[a-z0-9_]{1,40}$')][string]$Profile = ''
)
$ErrorActionPreference = 'Stop'

$root = Split-Path $PSScriptRoot -Parent
# The real interpreter path (not the Microsoft Store alias).
$py = (& python -c "import sys; print(sys.executable)").Trim()
$pyw = Join-Path (Split-Path $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { throw "pythonw.exe not found next to $py" }
& $py -c "import tkinter" 2>$null
if ($LASTEXITCODE -ne 0) { throw "This Python has no tkinter. Reinstall Python with 'tcl/tk and IDLE' ticked." }

if ($Role -eq 'motion') { $name = 'GTA Motion'; $icon = 'gta_motion.ico' }
else { $name = 'GTA Wheel Bridge'; $icon = 'gta_wheel_bridge.ico' }

if ($Profile) {
    if (-not (Test-Path (Join-Path $root "filming\$Profile.json"))) { throw "No filming profile filming\$Profile.json" }
    $name = "$name (FILM - $Profile)"
}
$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk"
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$(Join-Path $root 'launcher\gta_launcher.py')`" $Role $Profile".Trim()
$s.WorkingDirectory = $root
$s.IconLocation = Join-Path $root "launcher\$icon"
$s.Description = "$name launcher"
$s.Save()
Write-Host "Desktop shortcut created: $lnk"
