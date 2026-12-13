# VORTEX AI 2.0 — Multi-Account Quantitative Research & Shadow Platform

VORTEX AI 2.0 is a modular, broker-independent quantitative research, risk-control, and shadow-execution platform built for Windows 11 desktop operation with MetaTrader 5 (MT5).

## Current Operational & Strategy Status
- **Execution Mode:** `SHADOW_ONLY=True` (all 5 execution locks permanently enforced: `HARD_DISARMED=True`, `SHADOW_ONLY=True`, `ORDER_EXECUTION_ENABLED=False`, `LIVE_TRADING_ENABLED=False`, `STAGE2_PERMANENTLY_DISARMED=True`).
- **Strategy Qualification Status:** `NO_ROBUST_EDGE_FOUND_0_OF_7` — none of the 7 researched instruments (`XAUUSD`, `EURUSD`, `GBPUSD`, `USDJPY`, `NAS100`, `US30`, `BTCUSD`) has qualified for live trading.
- **Configured Reference Capital:** `$200.00` (`INITIAL_CAPITAL_USD`), with multi-account reference tracking for **Octa** (`~$205.00`) and **Vantage** (`~$207.00`), combined `~$412.00`.
- **Hard Risk Caps:** `$1.00` maximum individual trade risk (inclusive of spread, commission, and slippage), `$4.00` maximum combined aggregate open risk across all accounts, and strict downward volume rounding (`NO_UPWARD_VOLUME_ROUNDING=True`).

## Quick Start (Windows 11)
```powershell
git clone <YOUR_REPO_URL>
cd vortexbot.ai
.\scripts\windows\install_windows.ps1
.\scripts\windows\setup_environment.ps1
# Edit .env and accounts.json locally (never commit secrets)
.\scripts\windows\preflight_windows.ps1
.\scripts\windows\start_vortex_shadow.ps1 -DryRun
```

## Documentation
- [Windows 11 Installation Guide](docs/INSTALLATION_WINDOWS.md)
- [Multi-Account Setup (Octa & Vantage)](docs/MULTI_ACCOUNT_SETUP.md)
- [AI/ML & Research Architecture](docs/AI_ML_ARCHITECTURE.md)
- [Risk Management & Capital Controls](docs/RISK_MANAGEMENT.md)
- [Operations Runbook](docs/OPERATIONS_RUNBOOK.md)
- [Security & Execution Firewall](docs/SECURITY.md)
- [Known Limitations](docs/KNOWN_LIMITATIONS.md)
- [Deployment Checklist](docs/DEPLOYMENT_CHECKLIST.md)
