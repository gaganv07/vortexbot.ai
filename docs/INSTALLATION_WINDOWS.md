# Windows 11 Installation Guide

## Hardware & OS Target
- **OS:** Windows 11 (64-bit)
- **Python:** `3.11.9` (see `.python-version`)
- **Memory Profile:** 12 GB RAM desktop profile (`MAX_RAM_USAGE_PCT=85.0`, `MIN_DISK_FREE_GB=5.0`)

## Step-by-Step Setup
1. Install Python 3.11.9 and ensure `python --version` resolves cleanly.
2. Run `.\scripts\windows\install_windows.ps1` to create `.venv` and install pinned dependencies from `requirements.txt`.
3. Run `.\scripts\windows\setup_environment.ps1` to generate `.env` and `accounts.json` from `.env.example` and `accounts.example.json`, plus required runtime directories (`logs/`, `database/`, `data/prospective/`, `reports/shadow/`).
4. Populate your local `.env` with `OCTA_MT5_*` and `VANTAGE_MT5_*` environment variables. Never store plaintext passwords in `accounts.json`.
5. Run `.\scripts\windows\preflight_windows.ps1` to verify all 5 execution locks, the frozen `hypotheses.py` SHA-256, and RAM/disk capacity.
6. Verify startup with `.\scripts\windows\start_vortex_shadow.ps1 -DryRun`, then start shadow monitoring with `.\scripts\windows\start_vortex_shadow.ps1`.
7. Check health via `.\scripts\windows\health_check.ps1` and stop cleanly via `.\scripts\windows\stop_vortex.ps1`.
