"""Plan demand for shared Run inputs without fetching candles."""

import json
from dataclasses import dataclass

from domain.types import BacktestRequest
from strategies.base import IndicatorFeatureRequirement, StrategyDefinition

from data.indicator_inputs import needs_source_inputs
from data.warmup import compute_fetch_start_ms, compute_required_warmup_bars


def candle_group(request: BacktestRequest, symbol: str, timeframe: str) -> str:
    market_id = (
        request.instrument.symbol_id
        if request.instrument is not None and symbol == request.symbols[0]
        else None
    )
    return json.dumps(["candles", request.exchange, symbol, market_id, timeframe])


def indicator_group(request: BacktestRequest, item: IndicatorFeatureRequirement) -> str:
    symbol = request.symbols[0]
    return json.dumps(
        [
            "indicator",
            candle_group(request, symbol, request.timeframe),
            item.indicator_id,
            dict(item.parameters),
            item.output_asset,
            item.resolve_output_key(symbol),
            item.capture_at_utc_minute,
        ],
        sort_keys=True,
    )


@dataclass(frozen=True)
class RunInputs:
    history_start: int
    predecessors: int
    groups: dict[str, tuple[object, ...]]


def plan_inputs(request: BacktestRequest, strategy: StrategyDefinition) -> RunInputs:
    symbol = request.symbols[0]
    warmup = compute_required_warmup_bars(strategy)
    uses_source_inputs = needs_source_inputs(strategy)
    if uses_source_inputs:
        from data.market_data import source_history

        sources, start, predecessors = source_history(request, strategy)
    else:
        sources = {symbol}
        start = compute_fetch_start_ms(
            start_ms=request.start_ms, timeframe=request.timeframe, warmup_bars=warmup
        )
        predecessors = warmup - 1
    candles = {candle_group(request, source, request.timeframe) for source in sources}
    if request.execution.execution_mode == "orders":
        candles.add(candle_group(request, symbol, "M1"))
    groups: dict[str, tuple[object, ...]] = {group: (group,) for group in candles}
    for item in strategy.indicator_requirements:
        group = indicator_group(request, item)
        groups[group] = (group, uses_source_inputs, start, predecessors, request.end_ms)
    return RunInputs(start, predecessors, groups)
