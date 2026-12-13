"""
tests/test_pr27_audit_quality_features.py — Regression Tests for PR #27 Audit
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from vortex2.data.quality import MarketDataQualityChecker, validate_broker_spec
from vortex2.features.extractor import CanonicalFeatureExtractor
from vortex2.features.schema import CANONICAL_FEATURE_NAMES, feature_schema_sha256
from app.session import SessionFilter


def test_validate_broker_spec_handles_invalid_digits_and_values_safely():
    base = {
        "canonical": "EURUSD",
        "point": 0.00001,
        "tick_size": 0.00001,
        "tick_value": 1.0,
        "contract_size": 100000.0,
        "volume_step": 0.01,
        "digits": 5,
    }
    assert validate_broker_spec(base).passed is True

    for bad_digits in ("abc", None, True, 3.5, -1, 9, float("nan")):
        bad = {**base, "digits": bad_digits}
        res = validate_broker_spec(bad)
        assert res.passed is False
        assert any("digits" in r for r in res.reasons)

    bad_num = {**base, "tick_value": -1.0, "contract_size": "nan"}
    res_num = validate_broker_spec(bad_num)
    assert res_num.passed is False
    assert len(res_num.reasons) >= 2


def test_check_ohlcv_gaps_staleness_duplicates_monotonicity_and_naive_now():
    checker = MarketDataQualityChecker(max_freshness_s=300.0)
    t0 = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)
    # Include a 3-hour gap on M15 (missing_gap_count == 1) and stale timestamp
    ts = [t0, t0 + timedelta(minutes=15), t0 + timedelta(hours=3)]
    df = pd.DataFrame({
        "ts_utc": ts,
        "open": [1.08, 1.081, 1.082],
        "high": [1.082, 1.083, 1.084],
        "low": [1.079, 1.080, 1.081],
        "close": [1.081, 1.082, 1.083],
    })
    res = checker.check_ohlcv(df, symbol="EURUSD", timeframe="M15", now_utc=datetime(2026, 1, 6, 0, 0))
    assert res.passed is True
    assert res.missing_gap_count == 1
    assert res.is_fresh is False

    # Duplicate timestamp -> passed=False
    df_dup = pd.concat([df, df.iloc[[2]]], ignore_index=True)
    assert checker.check_ohlcv(df_dup, symbol="EURUSD", timeframe="M15").passed is False

    # Non-monotonic timestamp -> passed=False
    df_dec = df.iloc[[0, 2, 1]].reset_index(drop=True)
    assert checker.check_ohlcv(df_dec, symbol="EURUSD", timeframe="M15").passed is False

    # Missing columns -> passed=False
    assert checker.check_ohlcv(df.drop(columns=["close"]), symbol="EURUSD", timeframe="M15").passed is False


def test_check_ticks_missing_cols_malformed_values_and_invalid_ts():
    checker = MarketDataQualityChecker(max_freshness_s=60.0)
    # Missing required columns must fail cleanly (no KeyError)
    res_missing = checker.check_ticks(pd.DataFrame({"ts_utc": ["2026-01-05T10:00:00Z"], "bid": [1.08]}), symbol="EURUSD")
    assert res_missing.passed is False
    assert "Missing required tick columns" in res_missing.reasons[0]

    # Malformed non-numeric tick bid/ask + invalid timestamp must fail cleanly (no ValueError)
    df_bad = pd.DataFrame({
        "ts_utc": ["2026-01-05T10:00:00Z", "not-a-timestamp"],
        "bid": ["1.0850", "bad_num"],
        "ask": ["1.0851", "1.0852"],
    })
    res_bad = checker.check_ticks(df_bad, symbol="EURUSD", now_utc=datetime(2026, 1, 5, 10, 0, 10))
    assert res_bad.passed is False
    assert res_bad.invalid_price_count == 1
    assert any("invalid/unparseable tick timestamps" in r for r in res_bad.reasons)

    # Same-millisecond valid quotes allowed
    df_ok = pd.DataFrame({
        "ts_utc": ["2026-01-05T10:00:00.000Z", "2026-01-05T10:00:00.000Z"],
        "bid": [1.0850, 1.0851],
        "ask": [1.0851, 1.0852],
    })
    res_ok = checker.check_ticks(df_ok, symbol="EURUSD", now_utc=datetime(2026, 1, 5, 10, 0, 5, tzinfo=timezone.utc))
    assert res_ok.passed is True
    assert res_ok.is_fresh is True


def test_extractor_schema_parity_hash_determinism_and_point_in_time():
    assert len(CANONICAL_FEATURE_NAMES) == 20
    assert feature_schema_sha256() == feature_schema_sha256()

    t0 = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    rows = 140
    ts = [t0 + timedelta(minutes=15 * i) for i in range(rows)]
    closes = np.linspace(1.0800, 1.0940, rows)
    df = pd.DataFrame({
        "ts_utc": ts,
        "open": closes - 0.0002,
        "high": closes + 0.0004,
        "low": closes - 0.0004,
        "close": closes,
        "tick_volume": np.full(rows, 100.0),
        "spread_price": np.full(rows, 0.00012),
        "spread_known": np.ones(rows, dtype=bool),
    })

    ext = CanonicalFeatureExtractor()
    feat_df = ext.transform_dataframe(df, symbol="EURUSD", timeframe="M15")
    for col in CANONICAL_FEATURE_NAMES:
        assert col in feat_df.columns

    # Point-in-time at t0 + 15*138 minutes + 5 minutes:
    # Bar 138 opened at 138*15m and became available at 139*15m (future relative to +5m!),
    # so latest available bar must be Bar 137 (opened at 137*15m, available at 138*15m).
    eval_ts = t0 + timedelta(minutes=15 * 138 + 5)
    pit = ext.extract_point_in_time(df, eval_ts_utc=eval_ts, symbol="EURUSD", timeframe="M15")
    assert pit is not None
    assert pit["ts_open_utc"] == (t0 + timedelta(minutes=15 * 137)).isoformat()
    assert pit["available_at_utc"] == (t0 + timedelta(minutes=15 * 138)).isoformat()
    assert set(pit["features"].keys()) == set(CANONICAL_FEATURE_NAMES)


def test_session_filter_evaluate_deterministic_historical_timestamps():
    sf = SessionFilter()
    # London/NY overlap (14:00 UTC on a Monday) vs weekend (Saturday)
    london_ny = datetime(2026, 1, 5, 14, 0, tzinfo=timezone.utc)
    weekend_naive = datetime(2026, 1, 3, 14, 0)
    s_active = sf.evaluate(now=london_ny)
    assert s_active.is_weekend is False
    assert s_active.session_quality > 0.0

    s_wknd = sf.evaluate(now=weekend_naive)
    assert s_wknd.is_weekend is True
    assert s_wknd.session_quality == 0.0
