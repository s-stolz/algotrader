"""Indicator-engine feature integration for vectorized backtests."""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd
from strategies.base import IndicatorFeatureRequirement, StrategyDefinition


def build_feature_frame(
    *,
    bars: pd.DataFrame,
    strategy: StrategyDefinition,
    timeframe: str | None = None,
    feature_bars: Mapping[str, pd.DataFrame] | None = None,
) -> pd.DataFrame:
    """Attach strategy-required indicator features to normalized bars."""

    indicator_requirements = _extract_indicator_requirements(strategy)
    if not indicator_requirements:
        return bars.copy()

    from strategy_engine.indicator_inputs import needs_source_inputs
    from strategy_engine.source_features import build_source_features

    if needs_source_inputs(strategy):
        if timeframe is None:
            raise ValueError("Source indicators require a timeframe")
        return build_source_features(
            bars=bars,
            strategy=strategy,
            timeframe=timeframe,
            feature_bars=feature_bars or {},
        )

    from indicator_engine import run as run_indicator

    feature_input = _build_indicator_input_frame(bars)
    featured = bars.copy()

    for requirement in indicator_requirements:
        indicator_id = requirement.indicator_id
        params = dict(requirement.parameters)
        output_column = requirement.feature_name

        result_df = run_indicator(indicator_id, feature_input, params)
        if result_df.empty:
            raise ValueError(f"Indicator '{indicator_id}' returned no rows")

        resolved_key = _resolve_output_key(
            result_df.columns,
            output_key=requirement.resolve_output_key(str(bars["symbol"].iloc[0])),
            indicator_id=indicator_id,
        )
        feature_values = np.asarray(
            pd.to_numeric(result_df[resolved_key], errors="coerce"),
            dtype=np.float64,
        )
        featured[output_column] = feature_values

    return featured


def _extract_indicator_requirements(
    strategy: StrategyDefinition,
) -> list[IndicatorFeatureRequirement]:
    return list(strategy.indicator_requirements)


def _build_indicator_input_frame(bars: pd.DataFrame) -> pd.DataFrame:
    field_columns = ["open", "high", "low", "close", "volume"]
    frame = bars.loc[:, field_columns].copy()
    frame.index = pd.DatetimeIndex(pd.to_datetime(bars["timestamp_ms"], unit="ms", utc=True))
    return frame


def _resolve_output_key(
    columns: pd.Index,
    *,
    output_key: Any,
    indicator_id: str,
) -> str:
    if output_key is not None:
        key = str(output_key)
        if key not in columns:
            raise ValueError(
                "Indicator "
                f"'{indicator_id}' output key '{key}' was not found in columns {list(columns)}"
            )
        return key

    if len(columns) == 1:
        return str(columns[0])

    raise ValueError(
        "Indicator "
        f"'{indicator_id}' returned multiple outputs {list(columns)} but no output_key was provided"
    )
