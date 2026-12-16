"""Aligned indicator inputs and causal availability, separate from execution bars."""

from typing import Mapping

import numpy as np
import pandas as pd
from indicator_engine import BarTensor, get_registry
from indicator_engine.adapters.history import IndicatorInput, prepare_daily_inputs
from indicator_engine.core.history import validate_daily_interval
from strategies.base import IndicatorFeatureRequirement, StrategyDefinition

from strategy_engine.warmup import timeframe_to_minutes


def needs_source_inputs(strategy: StrategyDefinition) -> bool:
    registry = get_registry()
    return any(
        item.capture_at_utc_minute is not None
        or registry.get(item.indicator_id).spec.required_assets
        or registry.get(item.indicator_id).spec.resolve_input_history(dict(item.parameters)).anchor
        != "rolling"
        for item in strategy.indicator_requirements
    )


def _validate_capture_timeframe(requirement: IndicatorFeatureRequirement, timeframe: str) -> None:
    if requirement.capture_at_utc_minute is not None:
        minutes = timeframe_to_minutes(timeframe)
        if 1440 % minutes or requirement.capture_at_utc_minute % minutes:
            raise ValueError("Daily feature capture must align with the timeframe")


def validate_session_timeframes(
    strategy: StrategyDefinition, timeframe: str, start_ms: int
) -> None:
    registry = get_registry()
    interval = timeframe_to_minutes(timeframe) * 60_000
    for requirement in strategy.indicator_requirements:
        _validate_capture_timeframe(requirement, timeframe)
        spec = registry.get(requirement.indicator_id).spec
        history = spec.resolve_input_history(dict(requirement.parameters))
        if history.anchor != "rolling":
            validate_daily_interval(interval)
            history.session.bounds(start_ms).validate_candle_interval(interval)


def prepare_indicator_inputs(
    *,
    requirement: IndicatorFeatureRequirement,
    symbol: str,
    timeframe: str,
    bars: pd.DataFrame,
    feature_bars: Mapping[str, pd.DataFrame],
) -> list[IndicatorInput]:
    spec = get_registry().get(requirement.indicator_id).spec
    history = spec.resolve_input_history(dict(requirement.parameters))
    _validate_capture_timeframe(requirement, timeframe)
    if history.anchor != "rolling" and not spec.supports_update:
        raise ValueError("Anchored backtest indicators require incremental updates")
    assets = spec.required_assets or [symbol]
    sources = {**feature_bars, symbol: bars}
    missing = set(assets) - sources.keys()
    if missing:
        raise ValueError(f"Missing required indicator sources: {sorted(missing)}")
    fields = list(spec.required_fields)
    source_field = requirement.parameters.get("source")
    if source_field is not None and source_field not in fields:
        fields.append(str(source_field))
    frames = [_source_frame(sources[asset], fields, asset) for asset in assets]
    if history.anchor != "rolling":
        return prepare_daily_inputs(
            frames,
            assets,
            fields,
            bars["timestamp_ms"].to_numpy(dtype=np.int64),
            timeframe_to_minutes(timeframe) * 60_000,
            history.predecessor_bars,
            session=history.session,
        )
    timestamps = np.unique(np.concatenate([frame.index.to_numpy() for frame in frames]))
    data = np.stack([frame.reindex(timestamps).to_numpy() for frame in frames], axis=1)
    return [
        IndicatorInput(
            bars=BarTensor(data, timestamps, np.array(assets), np.array(fields)),
            available=np.asarray(np.isfinite(data).all(axis=(1, 2)), dtype=bool),
        )
    ]


def _source_frame(bars: pd.DataFrame, fields: list[str], asset: str) -> pd.DataFrame:
    if bars.empty:
        return pd.DataFrame(columns=pd.Index(fields), index=pd.Index([], dtype="int64"))
    missing = {"timestamp_ms", *fields} - set(bars.columns)
    if missing:
        raise ValueError(f"Indicator source missing columns: {sorted(missing)}")
    if "symbol" in bars and not bool(bars["symbol"].eq(asset).to_numpy().all()):
        raise ValueError(f"Indicator source contains candles from a different symbol than {asset}")
    frame = bars.loc[:, ["timestamp_ms", *fields]].copy()
    frame = frame.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    if frame["timestamp_ms"].isna().any():
        raise ValueError("Indicator source timestamps must be finite")
    frame["timestamp_ms"] = frame["timestamp_ms"].astype("int64")
    return frame.drop_duplicates("timestamp_ms", keep="last").set_index("timestamp_ms").sort_index()
