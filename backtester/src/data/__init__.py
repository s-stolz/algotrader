"""Data loading, normalization, and indicator integration."""

from strategy_engine.indicators import build_feature_frame
from strategy_engine.warmup import (
    compute_fetch_start_ms,
    compute_required_warmup_bars,
    trim_bars_for_execution,
)

from .market_data import load_market_data
from .normalization import normalize_bar_data

__all__ = [
    "build_feature_frame",
    "compute_fetch_start_ms",
    "compute_required_warmup_bars",
    "load_market_data",
    "normalize_bar_data",
    "trim_bars_for_execution",
]
