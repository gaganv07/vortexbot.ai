<#
.SYNOPSIS
    Prepares .env, accounts.json, and isolated portable MT5 directories from templates.
#>
[CmdletBinding()]
param(
    [string]$EnvTarget = ".env",
    [string]$AccountsTarget = "accounts.json"
)

$ErrorActionPreference = "Stop"
Write-Host "=== VORTEX AI 2.0 Environment Setup ===" -ForegroundColor Cyan

if (-not (Test-Path $EnvTarget)) {
    Copy-Item ".env.example" $EnvTarget
    Write-Host "Created $EnvTarget from .env.example. Fill in local credentials manually."
} else {
    Write-Host "$EnvTarget already exists; preserving existing file."
}

if (-not (Test-Path $AccountsTarget)) {
    Copy-Item "accounts.example.json" $AccountsTarget
    Write-Host "Created $AccountsTarget from accounts.example.json. Verify login/path fields."
} else {
    Write-Host "$AccountsTarget already exists; preserving existing file."
}

foreach ($dir in @("logs", "database", "data\prospective", "reports\shadow")) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Write-Host "Created directory: $dir"
    }
}

Write-Host "Environment setup complete. Never commit .env or accounts.json." -ForegroundColor Green
