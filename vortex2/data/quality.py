"""
vortex2/data/quality.py — Reproducible Market Data & Broker Specification Quality Checks

Enforces Stage 2 Data Quality gates:
  - Duplicate timestamp detection
  - Non-monotonic timestamp detection
  - Unexpected timestamp gap detection (accounting for weekday/weekend or session breaks)
  - Invalid / NaN / Inf / <=0 OHLC & high/low envelope checks
  - Invalid bid/ask checks (ask < bid or <= 0)
  - Spread validation & broker specification checks (point, tick_size, tick_value, contract_size)
  - Data freshness evaluation
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}


@dataclass(frozen=True)
class BrokerSpecCheckResult:
    passed: bool
    symbol: str
    reasons: List[str]


@dataclass(frozen=True)
class DataQualityResult:
    passed: bool
    symbol: str
    timeframe: str
    total_rows: int
    duplicate_count: int
    non_monotonic_count: int
    missing_gap_count: int
    invalid_price_count: int
    invalid_spread_count: int
    outlier_count: int
    spread_known_ratio: float
    freshness_age_s: Optional[float]
    is_fresh: bool
    reasons: List[str] = field(default_factory=list)
    digest_sha256: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def validate_broker_spec(spec: Dict[str, Any]) -> BrokerSpecCheckResult:
    reasons: List[str] = []
    sym = str(spec.get("canonical") or spec.get("symbol") or "UNKNOWN")
    for field_name in ("point", "tick_size", "tick_value", "contract_size", "volume_step"):
        val = spec.get(field_name)
        try:
            fval = float(val)
        except (TypeError, ValueError):
            reasons.append(f"Missing/non-numeric broker spec '{field_name}'")
            continue
        if not np.isfinite(fval) or fval <= 0:
            reasons.append(f"Invalid non-positive broker spec '{field_name}={fval}'")
    digits = spec.get("digits")
    if isinstance(digits, bool) or digits is None:
        reasons.append(f"Invalid digits={digits}")
    else:
        try:
            f_dig = float(digits)
            if (not np.isfinite(f_dig)) or f_dig != int(f_dig) or int(f_dig) < 0 or int(f_dig) > 8:
                reasons.append(f"Invalid digits={digits}")
        except (TypeError, ValueError):
            reasons.append(f"Invalid digits={digits}")
    return BrokerSpecCheckResult(passed=len(reasons) == 0, symbol=sym, reasons=reasons)


def dataframe_sha256(df: pd.DataFrame) -> str:
    payload = df.to_csv(index=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class MarketDataQualityChecker:
    """Deterministic validator for normalized OHLCV bars and tick tables."""

    def __init__(self, *, max_freshness_s: float = 300.0, jump_pct_threshold: float = 0.20):
        self.max_freshness_s = float(max_freshness_s)
        self.jump_pct_threshold = float(jump_pct_threshold)

    def check_ohlcv(
        self,
        df: pd.DataFrame,
        *,
        symbol: str,
        timeframe: str,
        now_utc: Optional[datetime] = None,
    ) -> DataQualityResult:
        reasons: List[str] = []
        if df is None or df.empty:
            return DataQualityResult(
                passed=False, symbol=symbol, timeframe=timeframe, total_rows=0,
                duplicate_count=0, non_monotonic_count=0, missing_gap_count=0,
                invalid_price_count=0, invalid_spread_count=0, outlier_count=0,
                spread_known_ratio=0.0, freshness_age_s=None, is_fresh=False,
                reasons=["Empty DataFrame"], digest_sha256="",
            )

        required = {"ts_utc", "open", "high", "low", "close"}
        if not required.issubset(set(df.columns)):
            missing = sorted(required - set(df.columns))
            return DataQualityResult(
                passed=False, symbol=symbol, timeframe=timeframe, total_rows=len(df),
                duplicate_count=0, non_monotonic_count=0, missing_gap_count=0,
                invalid_price_count=len(df), invalid_spread_count=0, outlier_count=0,
                spread_known_ratio=0.0, freshness_age_s=None, is_fresh=False,
                reasons=[f"Missing required columns: {missing}"], digest_sha256="",
            )

        ts = pd.to_datetime(df["ts_utc"], utc=True, errors="coerce")
        invalid_ts = int(ts.isna().sum())
        if invalid_ts > 0:
            reasons.append(f"{invalid_ts} invalid/unparseable timestamps")

        dup_count = int(ts.dropna().duplicated().sum())
        if dup_count > 0:
            reasons.append(f"{dup_count} duplicate timestamps detected")

        diffs = ts.dropna().diff().dt.total_seconds().iloc[1:]
        non_mono = int((diffs <= 0).sum()) if not diffs.empty else 0
        if non_mono > 0:
            reasons.append(f"{non_mono} non-monotonic timestamps detected")

        expected_step = TIMEFRAME_SECONDS.get(timeframe.upper(), 900)
        # Allow weekend breaks (>= 40h for non-24/7 FX/metals/indices) cleanly while flagging unexpected gaps.
        is_crypto = symbol.upper().startswith("BTC")
        if is_crypto:
            gap_mask = diffs > (expected_step * 2.5)
        else:
            gap_mask = (diffs > (expected_step * 2.5)) & (diffs < 140000)
        gap_count = int(gap_mask.sum()) if not diffs.empty else 0

        ohlc = df[["open", "high", "low", "close"]].astype(float)
        bad_nan = ~np.isfinite(ohlc.values)
        bad_nonpos = (ohlc.values <= 0)
        bad_hl = (ohlc["high"] < ohlc["low"]).values
        bad_env = (
            (ohlc["high"] < np.maximum(ohlc["open"], ohlc["close"]))
            | (ohlc["low"] > np.minimum(ohlc["open"], ohlc["close"]))
        ).values
        invalid_prices = int(bad_nan.any(axis=1).sum() + bad_nonpos.any(axis=1).sum() + bad_hl.sum() + bad_env.sum())
        if invalid_prices > 0:
            reasons.append(f"{invalid_prices} invalid OHLC price rows")

        invalid_spreads = 0
        spread_known_ratio = 0.0
        if "spread_pts" in df.columns:
            sp = df["spread_pts"]
            known_sp = sp.dropna()
            spread_known_ratio = float(len(known_sp) / len(df))
            if not known_sp.empty:
                invalid_spreads = int((known_sp.astype(float) < 0).sum())
                if invalid_spreads > 0:
                    reasons.append(f"{invalid_spreads} negative spreads")

        pct_jumps = ohlc["close"].pct_change().abs().dropna()
        outliers = int((pct_jumps > self.jump_pct_threshold).sum())

        ref_now = now_utc or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)
        else:
            ref_now = ref_now.astimezone(timezone.utc)
        valid_ts = ts.dropna()
        freshness_age = float((ref_now - valid_ts.max().to_pydatetime()).total_seconds()) if not valid_ts.empty else None
        is_fresh = freshness_age is not None and freshness_age <= self.max_freshness_s

        passed = (
            invalid_ts == 0
            and dup_count == 0
            and non_mono == 0
            and invalid_prices == 0
            and invalid_spreads == 0
        )

        return DataQualityResult(
            passed=passed,
            symbol=symbol,
            timeframe=timeframe,
            total_rows=int(len(df)),
            duplicate_count=dup_count,
            non_monotonic_count=non_mono,
            missing_gap_count=gap_count,
            invalid_price_count=invalid_prices,
            invalid_spread_count=invalid_spreads,
            outlier_count=outliers,
            spread_known_ratio=round(spread_known_ratio, 4),
            freshness_age_s=round(freshness_age, 2) if freshness_age is not None else None,
            is_fresh=is_fresh,
            reasons=reasons,
            digest_sha256=dataframe_sha256(df),
        )

    def check_ticks(
        self,
        df: pd.DataFrame,
        *,
        symbol: str,
        now_utc: Optional[datetime] = None,
    ) -> DataQualityResult:
        reasons: List[str] = []
        if df is None or df.empty:
            return DataQualityResult(
                passed=False, symbol=symbol, timeframe="TICK", total_rows=0,
                duplicate_count=0, non_monotonic_count=0, missing_gap_count=0,
                invalid_price_count=0, invalid_spread_count=0, outlier_count=0,
                spread_known_ratio=0.0, freshness_age_s=None, is_fresh=False,
                reasons=["Empty Tick DataFrame"],
            )

        required_tick = {"ts_utc", "bid", "ask"}
        if not required_tick.issubset(set(df.columns)):
            missing = sorted(required_tick - set(df.columns))
            return DataQualityResult(
                passed=False, symbol=symbol, timeframe="TICK", total_rows=len(df),
                duplicate_count=0, non_monotonic_count=0, missing_gap_count=0,
                invalid_price_count=len(df), invalid_spread_count=0, outlier_count=0,
                spread_known_ratio=0.0, freshness_age_s=None, is_fresh=False,
                reasons=[f"Missing required tick columns: {missing}"], digest_sha256="",
            )

        ts = pd.to_datetime(df["ts_utc"], utc=True, errors="coerce")
        invalid_ts = int(ts.isna().sum())
        if invalid_ts > 0:
            reasons.append(f"{invalid_ts} invalid/unparseable tick timestamps")
        non_mono = int((ts.dropna().diff().dt.total_seconds().iloc[1:] < 0).sum()) if len(df) > 1 else 0

        bid = pd.to_numeric(df["bid"], errors="coerce").astype(float)
        ask = pd.to_numeric(df["ask"], errors="coerce").astype(float)
        bad_prices = int((~np.isfinite(bid) | ~np.isfinite(ask) | (bid <= 0) | (ask <= 0)).sum())
        bad_spreads = int((ask < bid).sum())
        if bad_prices > 0:
            reasons.append(f"{bad_prices} non-positive/non-finite bid/ask rows")
        if bad_spreads > 0:
            reasons.append(f"{bad_spreads} crossed quotes (ask < bid)")
        if non_mono > 0:
            reasons.append(f"{non_mono} decreasing tick timestamps")

        ref_now = now_utc or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)
        else:
            ref_now = ref_now.astimezone(timezone.utc)
        freshness_age = float((ref_now - ts.dropna().max().to_pydatetime()).total_seconds()) if not ts.dropna().empty else None
        passed = invalid_ts == 0 and non_mono == 0 and bad_prices == 0 and bad_spreads == 0

        return DataQualityResult(
            passed=passed,
            symbol=symbol,
            timeframe="TICK",
            total_rows=int(len(df)),
            duplicate_count=0,
            non_monotonic_count=non_mono,
            missing_gap_count=0,
            invalid_price_count=bad_prices,
            invalid_spread_count=bad_spreads,
            outlier_count=0,
            spread_known_ratio=1.0,
            freshness_age_s=round(freshness_age, 2) if freshness_age is not None else None,
            is_fresh=freshness_age is not None and freshness_age <= self.max_freshness_s,
            reasons=reasons,
            digest_sha256=dataframe_sha256(df),
        )
