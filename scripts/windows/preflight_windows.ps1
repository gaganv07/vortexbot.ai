<#
.SYNOPSIS
    Runs Windows 11 preflight checks: execution locks, frozen hash, RAM/disk, Python deps.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = ".venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }

Write-Host "=== VORTEX AI 2.0 Windows 11 Preflight ===" -ForegroundColor Cyan

# 1. Verify Execution Locks & Frozen Hash
$checkScript = @"
import hashlib
from pathlib import Path
from app.execution_lock import HARD_DISARMED, SHADOW_ONLY, ORDER_EXECUTION_ENABLED, LIVE_TRADING_ENABLED
from vortex2.security.execution_firewall import STAGE2_PERMANENTLY_DISARMED
from vortex2.multi_account.portfolio_risk import LIVE_STRATEGY_QUALIFICATION_STATUS
from vortex2.multi_account.monitoring import ResourceWatchdog

assert HARD_DISARMED is True
assert SHADOW_ONLY is True
assert ORDER_EXECUTION_ENABLED is False
assert LIVE_TRADING_ENABLED is False
assert STAGE2_PERMANENTLY_DISARMED is True

hyp = Path('vortex2/strategies/asymmetric_opportunity/hypotheses.py').read_bytes()
sha = hashlib.sha256(hyp).hexdigest()
expected = '4ad2373dc37209cdf94b85359acbc3ee41ff87baecd518952476a899c735621b'
assert sha == expected, f'Frozen hash mismatch: {sha}'

snap = ResourceWatchdog().sample('.')
print(f'LOCKS=OK FROZEN_SHA=OK QUAL={LIVE_STRATEGY_QUALIFICATION_STATUS} RAM_USED={snap.ram_used_pct}% DISK_FREE={snap.disk_free_gb}GB')
"@

& $PythonExe -c $checkScript
if ($LASTEXITCODE -ne 0) {
    throw "Preflight verification failed."
}

Write-Host "Preflight PASSED (Shadow-Only Mode Enforced)." -ForegroundColor Green
