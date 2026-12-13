<#
.SYNOPSIS
    Gracefully stops the VORTEX AI 2.0 Shadow Monitor process using its PID file.
#>
[CmdletBinding()]
param(
    [string]$PidFile = "logs\vortex_shadow.pid"
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $PidFile)) {
    Write-Host "No PID file found at $PidFile. Nothing to stop." -ForegroundColor Yellow
    exit 0
}

$targetPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
if ($targetPid) {
    $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    if ($proc) {
        Write-Host "Stopping VORTEX Shadow Monitor PID $targetPid..."
        Stop-Process -Id $targetPid -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
}
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
Write-Host "VORTEX Shadow Monitor stopped cleanly." -ForegroundColor Green
