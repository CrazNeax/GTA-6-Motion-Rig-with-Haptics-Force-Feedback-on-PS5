# Registers simhub/GTA6Motion.simdef with SimHub on the RIG PC.
# SimHub finds external sims through a one-line .simlink file holding the
# definition's path. Run again whenever the repo moves; it rewrites the link.
#   powershell -ExecutionPolicy Bypass -File simhub\register_simhub.ps1
# Restart SimHub afterwards if it was open.

$ErrorActionPreference = 'Stop'
$simdef = Join-Path $PSScriptRoot 'GTA6Motion.simdef'
$id = (Get-Content $simdef -Raw | ConvertFrom-Json).UniqueId
$dir = Join-Path $env:LOCALAPPDATA 'SimHub\ExternalSims\Registrations'
New-Item -ItemType Directory -Force $dir | Out-Null
$link = Join-Path $dir "$id.simlink"
[IO.File]::WriteAllText($link, (Resolve-Path $simdef).Path)
Write-Host "Registered: $link -> $((Resolve-Path $simdef).Path)"
