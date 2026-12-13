<#
.SYNOPSIS
    Checks VORTEX AI 2.0 shadow process health, RAM/disk budget, and lock integrity.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = ".venv\Scripts\python.exe",
    [string]$PidFile = "logs\vortex_shadow.pid"
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }

Write-Host "=== VORTEX AI 2.0 Health Check ===" -ForegroundColor Cyan

if (Test-Path $PidFile) {
    $targetPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    if ($proc) {
        Write-Host "Shadow Process: RUNNING (PID $targetPid, WS=$([math]::Round($proc.WorkingSet64 / 1MB, 1)) MB)" -ForegroundColor Green
    } else {
        Write-Host "Shadow Process: NOT RUNNING (stale PID file $targetPid)" -ForegroundColor Yellow
    }
} else {
    Write-Host "Shadow Process: STOPPED (no PID file)" -ForegroundColor Yellow
}

& $PythonExe -c "import json; from vortex2.multi_account.monitoring import UnifiedMonitor; print(json.dumps(UnifiedMonitor().summary('.'), indent=2))"
