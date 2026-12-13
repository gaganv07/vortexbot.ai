# Deployment Checklist (Windows 11 Shadow Readiness)

- [ ] Python `3.11.9` installed and `.venv` created via `install_windows.ps1`
- [ ] `.env` and `accounts.json` created locally from templates (never committed)
- [ ] Separate portable MT5 terminal directories configured for Octa (`C:\MT5_Terminals\Octa`) and Vantage (`C:\MT5_Terminals\Vantage`)
- [ ] `preflight_windows.ps1` passes (`LOCKS=OK`, frozen `hypotheses.py` SHA-256 `4ad2373dc37209cdf94b85359acbc3ee41ff87baecd518952476a899c735621b`)
- [ ] `pytest -q -rs` passes with zero failures
- [ ] `start_vortex_shadow.ps1 -DryRun` succeeds
- [ ] `health_check.ps1` confirms RAM/disk within 12 GB desktop budget
