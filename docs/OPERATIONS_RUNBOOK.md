# Operations Runbook (Windows 11)

## Daily Shadow Operations
1. **Preflight:** `.\scripts\windows\preflight_windows.ps1`
2. **Dry-Run Check:** `.\scripts\windows\start_vortex_shadow.ps1 -DryRun`
3. **Start Shadow Monitor:** `.\scripts\windows\start_vortex_shadow.ps1`
4. **Health Check:** `.\scripts\windows\health_check.ps1`
5. **Graceful Shutdown:** `.\scripts\windows\stop_vortex.ps1`

## Recovery & Checkpoints
- `GracefulRecoveryManager` writes atomic JSON checkpoints (`logs/multi_account_checkpoint.json`).
- `ExecutionAuditLogger` records every shadow intent to append-only JSONL without credentials.
- If `ResourceWatchdog` detects RAM > 85% (on the 12 GB RAM profile) or free disk < 5 GB, `UnifiedMonitor` emits a `WARNING` alert.
