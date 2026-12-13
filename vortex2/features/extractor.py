"""
vortex2/features/extractor.py — Canonical Causal Feature Extractor

Guarantees identical online (live streaming) and offline (Parquet training)
feature computation by routing both `transform_dataframe()` and
`extract_point_in_time()` through the exact same vector calculation kernel.

Strict Point-in-Time Rule:
  An OHLCV bar opening at `ts_utc` becomes completely available only at:
      `available_at_utc = ts_utc + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])`
  When evaluating at `eval_ts_utc`, any bar whose `available_at_utc > eval_ts_utc`
  is strictly excluded BEFORE computing indicators, eliminating future leakage.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from app.session import SessionFilter
from vortex2.data.quality import TIMEFRAME_SECONDS
from vortex2.features.schema import (
    CANONICAL_FEATURE_NAMES,
    SCHEMA_VERSION,
    feature_schema_sha256,
)


def _ema_causal(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def _wilder_rsi_causal(closes: pd.Series, period: int = 14) -> pd.Series:
    delta = closes.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Where avg_loss == 0 and avg_gain > 0 -> 100.0; both 0 -> 50.0
    rsi = rsi.where(avg_loss != 0.0, np.where(avg_gain > 0.0, 100.0, 50.0))
    rsi.iloc[:period] = np.nan
    return rsi


def _atr_causal(highs: pd.Series, lows: pd.Series, closes: pd.Series, period: int = 14) -> pd.Series:
    prev_close = closes.shift(1)
    tr1 = highs - lows
    tr2 = (highs - prev_close).abs()
    tr3 = (lows - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    atr.iloc[: period - 1] = np.nan
    return atr


class CanonicalFeatureExtractor:
    """Single canonical implementation for offline Parquet & live inference features."""

    def __init__(self, session_filter: Optional[SessionFilter] = None):
        self._session = session_filter or SessionFilter()

    @property
    def schema_version(self) -> str:
        return SCHEMA_VERSION

    @property
    def schema_sha256(self) -> str:
        return feature_schema_sha256()

    def transform_dataframe(
        self,
        df_norm: pd.DataFrame,
        *,
        symbol: str,
        timeframe: str,
    ) -> pd.DataFrame:
        """
        Compute causal `vortex2_core_v1` features across a normalized UTC DataFrame.
        Every row reflects information available strictly at `available_at_utc`.
        """
        if df_norm is None or df_norm.empty:
            return pd.DataFrame()

        tf_upper = timeframe.upper()
        tf_sec = TIMEFRAME_SECONDS.get(tf_upper, 900)

        df = df_norm.sort_values("ts_utc").reset_index(drop=True).copy()
        ts_open = pd.to_datetime(df["ts_utc"], utc=True)
        ts_avail = ts_open + pd.to_timedelta(tf_sec, unit="s")

        o = df["open"].astype(float)
        h = df["high"].astype(float)
        l = df["low"].astype(float)
        c = df["close"].astype(float)
        vol = df["tick_volume"].astype(float) if "tick_volume" in df.columns else pd.Series(0.0, index=df.index)

        atr14 = _atr_causal(h, l, c, 14)
        atr_safe = atr14.clip(lower=1e-9)
        ema20 = _ema_causal(c, 20)
        ema50 = _ema_causal(c, 50)
        rsi14 = _wilder_rsi_causal(c, 14)

        log_ret = np.log(c / c.shift(1).replace(0.0, np.nan))
        realized_vol_20 = log_ret.rolling(20, min_periods=20).std()

        def _rolling_rank_last(arr: np.ndarray) -> float:
            if np.isnan(arr).any():
                return np.nan
            last = arr[-1]
            return float(np.sum(arr <= last) / len(arr))

        atr_pct_120 = atr14.rolling(120, min_periods=120).apply(_rolling_rank_last, raw=True)

        bar_rng = (h - l)
        rng_safe = bar_rng.replace(0.0, np.nan)
        body_to_range = ((c - o).abs() / rng_safe).fillna(0.0)
        upper_wick_ratio = ((h - np.maximum(o, c)) / rng_safe).fillna(0.0)
        lower_wick_ratio = ((np.minimum(o, c) - l) / rng_safe).fillna(0.0)

        vol_ma20 = vol.rolling(20, min_periods=20).mean().clip(lower=1.0)
        vol_rel_20 = vol / vol_ma20

        if "spread_price" in df.columns and "spread_known" in df.columns:
            sp_known = df["spread_known"].astype(bool)
            sp_price = pd.to_numeric(df["spread_price"], errors="coerce").astype(float)
            spread_atr_ratio = np.where(sp_known & sp_price.notna(), sp_price / atr_safe, np.nan)
            spread_known_num = sp_known.astype(float)
        else:
            spread_atr_ratio = np.full(len(df), np.nan, dtype=float)
            spread_known_num = np.zeros(len(df), dtype=float)

        hours = ts_avail.dt.hour + (ts_avail.dt.minute / 60.0)
        dows = ts_avail.dt.weekday.astype(float)
        hour_sin = np.sin(2.0 * math.pi * hours / 24.0)
        hour_cos = np.cos(2.0 * math.pi * hours / 24.0)
        dow_sin = np.sin(2.0 * math.pi * dows / 7.0)

        # Evaluate SessionFilter causally at each event's bar_close_utc timestamp
        sess_scores = np.array(
            [self._session.evaluate(now=t.to_pydatetime()).session_quality / 100.0 for t in ts_avail],
            dtype=float,
        )

        out = pd.DataFrame({
            "symbol": symbol.upper(),
            "timeframe": tf_upper,
            "ts_open_utc": ts_open,
            "available_at_utc": ts_avail,
            "schema_version": SCHEMA_VERSION,
            "ret_1_atr": (c - c.shift(1)) / atr_safe,
            "ret_3_atr": (c - c.shift(3)) / atr_safe,
            "ret_12_atr": (c - c.shift(12)) / atr_safe,
            "ema_gap_atr": (ema20 - ema50) / atr_safe,
            "close_ema20_dist_atr": (c - ema20) / atr_safe,
            "close_ema50_dist_atr": (c - ema50) / atr_safe,
            "rsi14_norm": (rsi14 - 50.0) / 50.0,
            "atr14_pct_price": (atr14 / c.clip(lower=1e-9)) * 100.0,
            "atr14_percentile_120": atr_pct_120,
            "realized_vol_20": realized_vol_20,
            "body_to_range": body_to_range,
            "upper_wick_ratio": upper_wick_ratio,
            "lower_wick_ratio": lower_wick_ratio,
            "vol_rel_20": vol_rel_20,
            "spread_atr_ratio": spread_atr_ratio,
            "spread_known": spread_known_num,
            "hour_sin_utc": hour_sin,
            "hour_cos_utc": hour_cos,
            "dow_sin_utc": dow_sin,
            "session_quality_norm": sess_scores,
        })
        return out

    def extract_point_in_time(
        self,
        df_norm: pd.DataFrame,
        *,
        eval_ts_utc: datetime,
        symbol: str,
        timeframe: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Point-in-time single-observation extraction for live inference or replay.
        Strictly filters out any bar whose `available_at_utc > eval_ts_utc`.
        """
        if df_norm is None or df_norm.empty:
            return None
        ref_ts = (
            eval_ts_utc.replace(tzinfo=timezone.utc)
            if eval_ts_utc.tzinfo is None
            else eval_ts_utc.astimezone(timezone.utc)
        )
        tf_sec = TIMEFRAME_SECONDS.get(timeframe.upper(), 900)
        ts_open = pd.to_datetime(df_norm["ts_utc"], utc=True)
        ts_avail = ts_open + pd.to_timedelta(tf_sec, unit="s")
        causal_df = df_norm.loc[ts_avail <= ref_ts].copy()
        if causal_df.empty:
            return None
        feat_df = self.transform_dataframe(causal_df, symbol=symbol, timeframe=timeframe)
        last = feat_df.iloc[-1]
        res: Dict[str, Any] = {
            "symbol": last["symbol"],
            "timeframe": last["timeframe"],
            "ts_open_utc": last["ts_open_utc"].isoformat(),
            "available_at_utc": last["available_at_utc"].isoformat(),
            "schema_version": SCHEMA_VERSION,
            "features": {name: (None if pd.isna(last[name]) else float(last[name])) for name in CANONICAL_FEATURE_NAMES},
        }
        return res
