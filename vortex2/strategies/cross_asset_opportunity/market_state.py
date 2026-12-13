"""
vortex2/strategies/cross_asset_opportunity/market_state.py
Causal market-state engine (compression, expansion, directional persistence, instability).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from vortex2.features.extractor import _atr_causal


def compute_market_state_features(df_m15: pd.DataFrame) -> pd.DataFrame:
    """Compute non-redundant causal market-state indicators on M15 OHLCV."""
    out = pd.DataFrame(index=df_m15.index)
    h = df_m15["high"].astype(float)
    l = df_m15["low"].astype(float)
    c = df_m15["close"].astype(float)
    sp = df_m15["spread_price"].astype(float)

    atr14 = _atr_causal(h, l, c, 14)
    atr_sma48 = atr14.rolling(48, min_periods=20).mean().replace(0.0, np.nan)
    atr_ratio = atr14 / atr_sma48

    # Kaufman-style causal efficiency ratio over 12 M15 bars (3 hours)
    net_move = (c - c.shift(12)).abs()
    path_len = c.diff().abs().rolling(12, min_periods=12).sum().replace(0.0, np.nan)
    eff_ratio = (net_move / path_len).fillna(0.0)

    # Signed 12-bar directional drift in ATR units
    dir_drift_atr = (c - c.shift(12)) / atr14.replace(0.0, np.nan)
    spread_atr = sp / atr14.replace(0.0, np.nan)

    # Market states: 0=compression, 1=normal, 2=expansion_persistent, 3=unstable_wide_spread
    state = np.ones(len(df_m15), dtype=int)
    state[(atr_ratio < 0.85).to_numpy()] = 0
    state[((atr_ratio > 1.15) & (eff_ratio > 0.35)).to_numpy()] = 2
    state[(spread_atr > 0.25).to_numpy()] = 3

    out["atr14"] = atr14
    out["ms_atr_ratio"] = atr_ratio
    out["ms_eff_ratio_12"] = eff_ratio
    out["ms_dir_drift_atr"] = dir_drift_atr
    out["ms_spread_atr"] = spread_atr
    out["ms_state"] = state
    return out
