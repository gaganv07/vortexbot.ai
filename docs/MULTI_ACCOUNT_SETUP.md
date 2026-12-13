# Multi-Account Setup (Octa & Vantage)

## Architecture Overview
VORTEX AI 2.0 isolates each MT5 account at the registry, adapter, terminal directory, magic number, health monitor, and state-synchronization layers (`vortex2/multi_account/`).

| Account ID | Broker | Reference Balance | Configured Capital | Magic Number | Portable Data Directory |
|---|---|---:|---:|---:|---|
| `octa_primary` | `octa` | ~$205.00 | $200.00 | `20250701` | `C:\MT5_Terminals\Octa` |
| `vantage_primary` | `vantage` | ~$207.00 | $200.00 | `20250702` | `C:\MT5_Terminals\Vantage` |

## Isolation Invariants
- **Separate Portable MT5 Terminals:** Octa and Vantage must never share `portable_terminal_directory`. `MultiAccountRegistry.register()` rejects shared directories.
- **Unique Magic Numbers & Login/Server Pairs:** Enforced at registration time.
- **Broker-Specific Symbol Mapping:** `OctaAdapter` and `VantageAdapter` resolve broker suffixes/aliases (`USTEC` -> `NAS100`, `DJ30` -> `US30`) transparently.
- **Shadow-Only Enforcement:** `shadow_only=True` is mandatory on every `AccountProfile`. `send_live_order()` always raises `ExecutionLockError`.
