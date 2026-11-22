from __future__ import annotations

import time
from typing import Optional

import pandas as pd
from db_accessor_client import normalize_timeframe_code, timeframe_to_minutes
from indicator_engine.adapters import bars_from_dataframe
from indicator_engine.core import ParamGrid
from indicator_engine.core.registry import ResumableIndicator

from app import (
    BATCH_ENGINE,
    ENGINE_REGISTRY,
    get_engine_id,
    get_indicator_metadata,
)
from app.candles import CANDLE_FIELDS, get_candles
from app.services.anchored_indicator_service import calculate_anchored_indicator
from app.services.candle_cache import CandleCache, IndicatorHandoff
from app.utils import (
    adjust_fetch_bounds,
    format_indicator_response,
    prepare_parameters,
    tensor_to_dataframe_single,
    trim_indicator_output,
)


async def _fetch_multi_asset_candles(
    *,
    required_assets: list[str],
    timeframe_code: str,
    fetch_start: Optional[int],
    end_ms: Optional[int],
    fetch_limit: Optional[int],
    exchange: Optional[str],
) -> pd.DataFrame:
    candles = await get_candles(
        symbol=required_assets,
        timeframe=timeframe_code,
        start_ms=fetch_start,
        end_ms=end_ms,
        limit=fetch_limit,
        exchange=exchange,
    )

    if candles.empty or candles.columns.nlevels != 2:
        return candles

    try:
        close_df = candles.xs("close", level=0, axis=1)
    except KeyError:
        return candles

    if close_df.empty:
        return candles

    available_assets = [asset for asset in required_assets if asset in close_df.columns]
    if available_assets:
        close_df = close_df[available_assets]

    aligned_index = close_df.dropna(how="any").index
    return candles.loc[aligned_index]


async def _fetch_single_asset_candles(
    *,
    symbol: str,
    timeframe_code: str,
    fetch_start: Optional[int],
    end_ms: Optional[int],
    fetch_limit: Optional[int],
    exchange: Optional[str],
    predecessor_bars: int = 0,
) -> pd.DataFrame:
    candles = await get_candles(
        symbol=symbol,
        timeframe=timeframe_code,
        start_ms=fetch_start,
        end_ms=end_ms,
        limit=fetch_limit,
        exchange=exchange,
    )
    if predecessor_bars and not candles.empty:
        first_ms = int(pd.Timestamp(candles.index[0]).value // 1_000_000)
        prior = await get_candles(
            symbol=symbol,
            timeframe=timeframe_code,
            start_ms=None,
            end_ms=first_ms,
            limit=predecessor_bars,
            exchange=exchange,
        )
        if not prior.empty:
            candles = pd.concat([prior, candles])
    return candles


async def run_historical_indicator(
    *,
    indicator_id: int,
    symbol: str,
    exchange: Optional[str],
    timeframe: str,
    start_ms: Optional[int],
    end_ms: Optional[int],
    limit: Optional[int],
    custom_parameters: dict,
    candle_cache: CandleCache,
) -> dict:
    timeframe_code = normalize_timeframe_code(timeframe)
    timeframe_minutes = timeframe_to_minutes(timeframe_code)
    metadata = get_indicator_metadata(indicator_id)

    parameters = prepare_parameters(
        metadata,
        custom_parameters,
        timeframe=timeframe_code,
        start_ms=start_ms,
        end_ms=end_ms,
        limit=limit,
    )
    indicator_params = {k: v for k, v in parameters.items() if k in metadata["parameters"]}

    engine_id = get_engine_id(indicator_id)
    indicator = ENGINE_REGISTRY.get(engine_id)
    history = indicator.spec.resolve_input_history(indicator_params)
    if history.anchor != "rolling":
        indicator_data = await calculate_anchored_indicator(
            engine_id=engine_id,
            parameters=indicator_params,
            symbol=symbol,
            exchange=exchange,
            timeframe=timeframe_code,
            start_ms=start_ms,
            end_ms=end_ms,
            limit=limit,
        )
        return format_indicator_response(indicator_data, metadata)
    warmup = max(indicator.spec.warmup(indicator_params), history.predecessor_bars + 1)
    required_assets = metadata.get("inputs", [])

    fetch_start, fetch_limit, orig_start, orig_limit = adjust_fetch_bounds(
        start_ms=start_ms,
        limit=limit,
        timeframe=timeframe_minutes,
        warmup=warmup,
    )

    read_started_at = time.time()
    if required_assets:
        candles = await _fetch_multi_asset_candles(
            required_assets=required_assets,
            timeframe_code=timeframe_code,
            fetch_start=fetch_start,
            end_ms=end_ms,
            fetch_limit=fetch_limit,
            exchange=exchange,
        )
    else:
        candles = await _fetch_single_asset_candles(
            symbol=symbol,
            timeframe_code=timeframe_code,
            fetch_start=start_ms if history.predecessor_bars else fetch_start,
            end_ms=end_ms,
            fetch_limit=limit if history.predecessor_bars and start_ms is not None else fetch_limit,
            exchange=exchange,
            predecessor_bars=warmup - 1 if history.predecessor_bars and start_ms is not None else 0,
        )

    if candles.empty:
        return format_indicator_response(pd.DataFrame(), metadata)

    param_grid = ParamGrid(indicator_params)
    capture_state = (
        not required_assets
        and isinstance(indicator, ResumableIndicator)
        and len(param_grid) == 1
        and all(field in candles for field in CANDLE_FIELDS)
    )
    bar_tensor = (
        bars_from_dataframe(candles.reindex(columns=CANDLE_FIELDS), assets=[symbol])
        if capture_state
        else bars_from_dataframe(candles)
    )
    indicator_result = BATCH_ENGINE.run(
        engine_id, bar_tensor, param_grid, capture_state=capture_state
    )
    indicator_raw = tensor_to_dataframe_single(indicator_result.tensor)

    if not required_assets:
        handoff = None
        if indicator_result.initial_state is not None:
            handoff = IndicatorHandoff(
                engine_id=engine_id,
                parameters=indicator_params,
                state=indicator_result.initial_state,
                seeded_bars=len(candles),
            )
        candle_cache.put_current(
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe_code,
            candles=candles,
            end_ms=end_ms,
            read_started_at=read_started_at,
            handoff=handoff,
        )

    dropna_how = "all" if required_assets else "any"
    indicator_data = trim_indicator_output(
        indicator_raw,
        original_start_ms=orig_start,
        original_limit=orig_limit,
        dropna_how=dropna_how,
    )

    return format_indicator_response(indicator_data, metadata)
