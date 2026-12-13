# Risk Management & Capital Controls

## Non-Negotiable Constants
- `INITIAL_CAPITAL_USD = 200.00` (configured reference capital preserved across all research and risk gates)
- `OCTA_REFERENCE_BALANCE_USD = 205.00`, `VANTAGE_REFERENCE_BALANCE_USD = 207.00`, `COMBINED_REFERENCE_CAPITAL_USD = 412.00`
- `MAX_RISK_PER_TRADE_USD = 1.00` (inclusive of stop distance, spread, commission, and slippage)
- `MAX_AGGREGATE_OPEN_RISK_USD = 4.00` (combined across Octa and Vantage)
- `NO_UPWARD_VOLUME_ROUNDING = True` (trades where `volume_min` exceeds `$1.00` risk are rejected with `MIN_VOLUME_EXCEEDS_RISK_CAP`)

## Mandatory Pre-Trade Guards (`MultiAccountPortfolioRiskManager`)
- `EQUITY_MISMATCH_BLOCKED`
- `INVALID_SPEC_BLOCKED`
- `INVALID_QUOTE_BLOCKED`
- `STALE_DATA_BLOCKED`
- `SPREAD_SPIKE_BLOCKED`
- `MARGIN_INSUFFICIENT_BLOCKED`
- `AGGREGATE_PORTFOLIO_RISK_EXCEEDED`
