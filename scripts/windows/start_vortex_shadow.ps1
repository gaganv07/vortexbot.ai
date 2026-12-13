<#
.SYNOPSIS
    Starts VORTEX AI 2.0 Multi-Account Shadow Monitor (strictly read-only / shadow-only).
#>
[CmdletBinding()]
param(
    [string]$PythonExe = ".venv\Scripts\python.exe",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }

& "$PSScriptRoot\preflight_windows.ps1" -PythonExe $PythonExe
if ($LASTEXITCODE -ne 0) { throw "Preflight failed; aborting startup." }

$pidFile = "logs\vortex_shadow.pid"
if (Test-Path $pidFile) {
    $existingPid = Get-Content $pidFile -ErrorAction SilentlyContinue
    if ($existingPid -and (Get-Process -Id $existingPid -ErrorAction SilentlyContinue)) {
        throw "VORTEX shadow process already running with PID $existingPid."
    }
}

$cmdArgs = "-m vortex2.multi_account.runner"
if ($DryRun) {
    Write-Host "[DRY-RUN] Would start: $PythonExe $cmdArgs (SHADOW_ONLY=True)" -ForegroundColor Yellow
    exit 0
}

$proc = Start-Process -FilePath $PythonExe -ArgumentList $cmdArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput "logs\vortex_shadow.out.log" -RedirectStandardError "logs\vortex_shadow.err.log"
$proc.Id | Out-File -FilePath $pidFile -Encoding ascii
Write-Host "Started VORTEX Shadow Monitor (PID $($proc.Id), SHADOW_ONLY=True)." -ForegroundColor Green
