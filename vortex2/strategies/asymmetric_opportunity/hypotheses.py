"""
vortex2/strategies/asymmetric_opportunity/hypotheses.py
Three independent causal intraday hypotheses for XAUUSD and US30:
- H1: Volatility compression-to-expansion transition (sig_comp_to_exp)
- H2: Session opening-range directional breakout (sig_orb_session)
- H3: Confirmed pivot failed-breakout / sweep reversal (sig_failed_bo_rev)
"""

from __future__ import annotations

from typing import List, Tuple

import numpy as np
import pandas as pd

from vortex2.strategies.cross_asset_opportunity.market_state import compute_market_state_features


def build_asymmetric_features(df_m15: pd.DataFrame, *, symbol: str) -> Tuple[pd.DataFrame, List[str]]:
    """Build strictly causal M15 features & 3 independent hypothesis signals."""
    df = df_m15.copy().sort_values("ts_utc").reset_index(drop=True)
    df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True).dt.as_unit("us")

    ms = compute_market_state_features(df)
    df["atr14"] = ms["atr14"]
    df["ms_atr_ratio"] = ms["ms_atr_ratio"]
    df["ms_eff_ratio_12"] = ms["ms_eff_ratio_12"]
    df["ms_dir_drift_atr"] = ms["ms_dir_drift_atr"]
    df["ms_spread_atr"] = ms["ms_spread_atr"]
    df["ms_state"] = ms["ms_state"]

    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    hr = df["ts_utc"].dt.hour
    wd = df["ts_utc"].dt.weekday < 5

    # H1: Compression-to-expansion transition (prior 6 bars had atr_ratio < 0.85, now ms_state == 2)
    prior_comp = (df["ms_atr_ratio"].shift(1).rolling(6, min_periods=3).min() < 0.85)
    h1_up = wd & prior_comp & (df["ms_state"] == 2) & (df["ms_dir_drift_atr"] > 0.5)
    h1_dn = wd & prior_comp & (df["ms_state"] == 2) & (df["ms_dir_drift_atr"] < -0.5)
    df["sig_comp_to_exp"] = np.where(h1_up, 1, np.where(h1_dn, -1, 0))

    # H2: Session Opening-Range Breakout (London 08-11 UTC for XAUUSD; NY 13-16 UTC for US30)
    sh, eh = (8, 12) if symbol == "XAUUSD" else (13, 17)
    sess_ok = wd & (hr >= sh) & (hr < eh)
    or_hi = h.shift(1).rolling(4, min_periods=4).max()
    or_lo = l.shift(1).rolling(4, min_periods=4).min()
    h2_up = sess_ok & (c > or_hi) & (df["ms_eff_ratio_12"] > 0.30) & (df["ms_spread_atr"] <= 0.25)
    h2_dn = sess_ok & (c < or_lo) & (df["ms_eff_ratio_12"] > 0.30) & (df["ms_spread_atr"] <= 0.25)
    df["sig_orb_session"] = np.where(h2_up, 1, np.where(h2_dn, -1, 0))

    # H3: Causal 3-bar confirmed pivot failed-breakout / sweep reversal
    piv_hi_c = h.shift(3)
    piv_lo_c = l.shift(3)
    sw_hi = piv_hi_c.where(piv_hi_c == h.rolling(7, min_periods=7).max()).ffill()
    sw_lo = piv_lo_c.where(piv_lo_c == l.rolling(7, min_periods=7).min()).ffill()
    rng = (h - l).replace(0.0, np.nan)
    h3_up = wd & sw_lo.notna() & (l < sw_lo) & (c > sw_lo) & (((np.minimum(o, c) - l) / rng) >= 0.30) & (c > o)
    h3_dn = wd & sw_hi.notna() & (h > sw_hi) & (c < sw_hi) & (((h - np.maximum(o, c)) / rng) >= 0.30) & (c < o)
    df["sig_failed_bo_rev"] = np.where(h3_up, 1, np.where(h3_dn, -1, 0))

    # Baseline reproduction signal (Phase 18 Own-Instrument MarketState)
    df["sig_p18_own_baseline"] = np.where(
        (df["ms_state"] == 2) & (df["ms_dir_drift_atr"] > 0.5), 1,
        np.where((df["ms_state"] == 2) & (df["ms_dir_drift_atr"] < -0.5), -1, 0),
    )

    feat_cols = ["ms_atr_ratio", "ms_eff_ratio_12", "ms_dir_drift_atr", "ms_spread_atr", "ms_state"]
    return df, feat_cols
