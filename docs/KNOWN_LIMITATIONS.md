# Known Limitations

1. **No Qualified Live Strategy (`0/7`):** As established in Phases 49–73, none of the 7 researched instruments (`XAUUSD`, `EURUSD`, `GBPUSD`, `USDJPY`, `NAS100`, `US30`, `BTCUSD`) has demonstrated a repeatable, cost-adjusted net edge (`LIVE_STRATEGY_QUALIFICATION_STATUS = "NO_ROBUST_EDGE_FOUND_0_OF_7"`).
2. **Shadow-Only Mode:** Live order submission is permanently disabled in code and configuration.
3. **Windows-Only MT5 Binary:** `MetaTrader5` Python package requires Windows 64-bit MT5 terminals (`terminal64.exe`); Linux/macOS environments can run the mock/shadow test suite only.
4. **Minimum Lot Economics:** On a `$200` reference account with a `$1.00` per-trade risk cap, `0.01` minimum lot rejects wide-stop setups (`MIN_VOLUME_EXCEEDS_RISK_CAP`).
