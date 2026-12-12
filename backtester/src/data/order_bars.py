"""Validated strategy and minute clocks for order execution."""

import numpy as np
import pandas as pd
from run_domain.types import BacktestRequest

from data.normalization import normalize_bar_data


def minute_bars(request: BacktestRequest, bars: pd.DataFrame) -> pd.DataFrame:
    raw = bars.copy()
    if "symbol" in raw:
        raw = raw.loc[raw["symbol"] == request.symbols[0]]
    times = np.asarray(pd.to_numeric(raw["timestamp_ms"], errors="raise"), dtype=np.float64)
    if not np.isfinite(times).all() or np.any(times % 60_000) or len(set(times)) != len(times):
        raise ValueError("Minute execution candles require unique integer minute timestamps")
    normalized = normalize_bar_data(bars=raw, symbol=request.symbols[0])
    result = normalized.loc[
        (normalized.timestamp_ms >= request.start_ms) & (normalized.timestamp_ms < request.end_ms)
    ].reset_index(drop=True)
    if result.empty:
        raise ValueError("No minute execution candles in requested interval")
    return result
