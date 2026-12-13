"""
vortex2/features/schema.py — Canonical Versioned Feature Contract (vortex2_core_v1)

Reconciles the VORTEX 1.x 15-feature online MLLayer vector (which depended on live
OrderFlow/DOM/News not present in historical bar CSVs) and the 20-feature research
OHLCV vector (research/ml_framework/dataset_real.py) into ONE canonical, causal,
versioned schema executed identically in offline training and live point-in-time inference.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Dict, List

SCHEMA_VERSION = "vortex2_core_v1"


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    dtype: str
    formula: str
    source_fields: List[str]
    timeframe: str
    availability_rule: str
    missing_value_treatment: str
    unit: str
    schema_version: str = SCHEMA_VERSION


CANONICAL_FEATURE_SPECS: List[FeatureSpec] = [
    FeatureSpec(
        name="ret_1_atr",
        dtype="float64",
        formula="(close[t] - close[t-1]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during warmup (<14 bars); dropped pre-training, abstain if NaN live",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="ret_3_atr",
        dtype="float64",
        formula="(close[t] - close[t-3]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during warmup (<14 bars)",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="ret_12_atr",
        dtype="float64",
        formula="(close[t] - close[t-12]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during warmup (<14 bars)",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="ema_gap_atr",
        dtype="float64",
        formula="(ema20[t] - ema50[t]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN until 50-bar EMA stabilized",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="close_ema20_dist_atr",
        dtype="float64",
        formula="(close[t] - ema20[t]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during warmup",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="close_ema50_dist_atr",
        dtype="float64",
        formula="(close[t] - ema50[t]) / max(atr14[t], 1e-9)",
        source_fields=["close", "high", "low"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN until 50-bar EMA stabilized",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="rsi14_norm",
        dtype="float64",
        formula="(wilder_rsi14[t] - 50.0) / 50.0",
        source_fields=["close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during <14 bar warmup",
        unit="dimensionless_[-1,1]",
    ),
    FeatureSpec(
        name="atr14_pct_price",
        dtype="float64",
        formula="(atr14[t] / max(close[t], 1e-9)) * 100.0",
        source_fields=["high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during <14 bar warmup",
        unit="percent_of_price",
    ),
    FeatureSpec(
        name="atr14_percentile_120",
        dtype="float64",
        formula="rolling_rank_pct(atr14[t-119:t+1]) in [0.0, 1.0]",
        source_fields=["high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN until 120 ATR observations exist",
        unit="quantile_[0,1]",
    ),
    FeatureSpec(
        name="realized_vol_20",
        dtype="float64",
        formula="std(log(close[t]/close[t-1]) over trailing 20 bars)",
        source_fields=["close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during <21 bars",
        unit="log_return_std",
    ),
    FeatureSpec(
        name="body_to_range",
        dtype="float64",
        formula="abs(close[t] - open[t]) / max(high[t] - low[t], 1e-9)",
        source_fields=["open", "high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="0.0 if range == 0",
        unit="ratio_[0,1]",
    ),
    FeatureSpec(
        name="upper_wick_ratio",
        dtype="float64",
        formula="(high[t] - max(open[t], close[t])) / max(high[t] - low[t], 1e-9)",
        source_fields=["open", "high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="0.0 if range == 0",
        unit="ratio_[0,1]",
    ),
    FeatureSpec(
        name="lower_wick_ratio",
        dtype="float64",
        formula="(min(open[t], close[t]) - low[t]) / max(high[t] - low[t], 1e-9)",
        source_fields=["open", "high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="0.0 if range == 0",
        unit="ratio_[0,1]",
    ),
    FeatureSpec(
        name="vol_rel_20",
        dtype="float64",
        formula="tick_volume[t] / max(mean(tick_volume[t-19:t+1]), 1.0)",
        source_fields=["tick_volume"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN during <20 bars",
        unit="multiple",
    ),
    FeatureSpec(
        name="spread_atr_ratio",
        dtype="float64",
        formula="spread_price[t] / max(atr14[t], 1e-9)",
        source_fields=["spread_price", "high", "low", "close"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="NaN when spread_known == False (never fabricated); companion flag spread_known",
        unit="atr_multiple",
    ),
    FeatureSpec(
        name="spread_known",
        dtype="float64",
        formula="1.0 if spread_known[t] else 0.0",
        source_fields=["spread_known"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="0.0 if missing",
        unit="binary_{0,1}",
    ),
    FeatureSpec(
        name="hour_sin_utc",
        dtype="float64",
        formula="sin(2 * pi * (bar_close_hour_utc + bar_close_min_utc/60) / 24.0)",
        source_fields=["ts_utc"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="Required valid UTC timestamp",
        unit="cyclical_[-1,1]",
    ),
    FeatureSpec(
        name="hour_cos_utc",
        dtype="float64",
        formula="cos(2 * pi * (bar_close_hour_utc + bar_close_min_utc/60) / 24.0)",
        source_fields=["ts_utc"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="Required valid UTC timestamp",
        unit="cyclical_[-1,1]",
    ),
    FeatureSpec(
        name="dow_sin_utc",
        dtype="float64",
        formula="sin(2 * pi * bar_close_weekday_utc / 7.0)",
        source_fields=["ts_utc"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="Required valid UTC timestamp",
        unit="cyclical_[-1,1]",
    ),
    FeatureSpec(
        name="session_quality_norm",
        dtype="float64",
        formula="SessionFilter.evaluate(now=bar_close_utc).session_quality / 100.0",
        source_fields=["ts_utc"],
        timeframe="native",
        availability_rule="bar_close_utc (ts_utc + timeframe_seconds)",
        missing_value_treatment="Deterministic evaluation at UTC event timestamp",
        unit="score_[0,1]",
    ),
]


CANONICAL_FEATURE_NAMES: List[str] = [f.name for f in CANONICAL_FEATURE_SPECS]


def feature_schema_definition() -> List[Dict]:
    return [asdict(f) for f in CANONICAL_FEATURE_SPECS]


def feature_schema_sha256() -> str:
    payload = json.dumps(feature_schema_definition(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
