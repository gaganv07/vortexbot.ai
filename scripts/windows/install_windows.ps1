<#
.SYNOPSIS
    Installs VORTEX AI 2.0 on Windows 11 (Python 3.11.9 virtual environment).
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "python",
    [string]$VenvPath = ".venv"
)

$ErrorActionPreference = "Stop"
Write-Host "=== VORTEX AI 2.0 Windows 11 Installer ===" -ForegroundColor Cyan

# Check Python 3.11+
$pyVer = & $PythonExe --version 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Python executable '$PythonExe' not found. Install Python 3.11.9 first."
}
Write-Host "Detected: $pyVer"

# Check system RAM (12 GB desktop profile advisory)
$cs = Get-CimInstance Win32_ComputerSystem
$ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 2)
Write-Host "System RAM: $ramGb GB (Recommended: 12 GB+)"

if (-not (Test-Path $VenvPath)) {
    Write-Host "Creating virtual environment at $VenvPath..."
    & $PythonExe -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment." }
}

$venvPy = Join-Path $VenvPath "Scripts\python.exe"
& $venvPy -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip." }

& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Failed to install requirements.txt." }

Write-Host "Installation complete. Next: run .\scripts\windows\setup_environment.ps1" -ForegroundColor Green
