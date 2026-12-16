"""Replay a single instrument's completed bars without execution or account state."""

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import pandas as pd
from domain.enums import AllowedDirections, StrategySignal
from domain.orders import OrderCommand, OrderProtection
from domain.types import BarView, ExecutionArrayBundle
from strategies.base import StrategyDefinition

from strategy_engine.feature_stream import EventDrivenFeatureStream, FeatureSnapshot
from strategy_engine.indicator_inputs import needs_source_inputs
from strategy_engine.order_bars import close_timestamps


@dataclass(frozen=True)
class TargetDecision:
    """A missing target holds exposure. Zero is an explicit exit."""

    boundary_ms: int
    signal: StrategySignal
    target_quantity: float | None
    protection: OrderProtection | None = None
    blocked_entry: StrategySignal | None = None


@dataclass(frozen=True)
class OrderDecision:
    boundary_ms: int
    commands: tuple[OrderCommand, ...]


def evaluate_completed_bars(
    strategy: StrategyDefinition,
    bars: pd.DataFrame,
    timeframe: str,
    allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    *,
    feature_bars: Mapping[str, pd.DataFrame] | None = None,
    history_complete: bool = True,
) -> Iterator[TargetDecision | OrderDecision]:
    """Emit candidates in close order. The caller checks signal eligibility against exposure."""
    if bars.empty:
        return
    if not bars.timestamp_ms.is_monotonic_increasing or not bars.timestamp_ms.is_unique:
        raise ValueError("Completed bars must have strictly increasing timestamps")
    symbol = str(bars.symbol.iloc[0])
    stream = EventDrivenFeatureStream(
        strategy=strategy,
        symbol=symbol,
        timeframe=timeframe,
        bars=bars if needs_source_inputs(strategy) else None,
        feature_bars=feature_bars,
    )
    previous = None
    columns = ["timestamp_ms", "symbol", "open", "high", "low", "close", "volume"]
    rows = bars[columns].itertuples(index=False, name=None)
    for row, boundary in zip(rows, close_timestamps(bars, timeframe), strict=True):
        bar = BarView(*row)
        snapshot = stream.update(bar)
        if snapshot is None:
            continue
        current = snapshot.features
        if not history_complete:
            current["indicators_available"] = 0.0
        if strategy.order_model is not None:
            commands = tuple(strategy.order_model.evaluate_close(boundary, previous, current))
            if any(command.effective_at_ms != boundary for command in commands):
                raise ValueError("Order commands must originate at the current strategy close")
            if not current.get("indicators_available", 1.0):
                commands = tuple(
                    command
                    for command in commands
                    if command.order is None or command.order.reduce_only
                )
            yield OrderDecision(boundary, commands)
        else:
            yield _evaluate_target(strategy, allowed_directions, boundary, snapshot, previous)
        previous = current


def _evaluate_target(
    strategy: StrategyDefinition,
    allowed_directions: AllowedDirections,
    boundary: int,
    snapshot: FeatureSnapshot,
    previous: Mapping[str, float] | None,
) -> TargetDecision:
    model = strategy.require_v1_parity_model()
    current = snapshot.features
    signal = StrategySignal(
        model.evaluate_sequential_signal(
            previous=previous, current=current, allowed_directions=allowed_directions
        )
    )
    quantity = target_quantity_for_signal(
        signal=signal,
        target_quantity=model.target_quantity,
        allowed_directions=allowed_directions,
    )
    blocked_entry = None
    if not quantity and allowed_directions != AllowedDirections.LONG_AND_SHORT:
        unrestricted = StrategySignal(
            model.evaluate_sequential_signal(previous=previous, current=current)
        ).target_signal
        if (
            unrestricted == StrategySignal.SHORT
            and allowed_directions == AllowedDirections.LONG_ONLY
        ) or (
            unrestricted == StrategySignal.LONG
            and allowed_directions == AllowedDirections.SHORT_ONLY
        ):
            blocked_entry = unrestricted
    if quantity is None:
        return TargetDecision(boundary, signal, None, blocked_entry=blocked_entry)
    transformed = strategy.transform_targets(
        ExecutionArrayBundle([snapshot.timestamp_ms], {snapshot.symbol: [quantity]})
    )
    (target,) = transformed.target_quantity_by_symbol[snapshot.symbol]
    if not math.isfinite(target):
        raise ValueError("Strategy target quantity must be finite")
    if allowed_directions == AllowedDirections.LONG_ONLY and target < 0:
        raise ValueError("allowed_directions=long_only requires non-negative target quantities")
    if allowed_directions == AllowedDirections.SHORT_ONLY and target > 0:
        raise ValueError("allowed_directions=short_only requires non-positive target quantities")
    protection = None
    if target:
        protection = (
            model.feature_protection.at_close(current[model.feature_protection.feature])
            if model.feature_protection
            else OrderProtection(
                stop_loss_pct=model.protective_exit.stop_loss_pct,
                take_profit_pct=model.protective_exit.take_profit_pct,
            )
        )
    return TargetDecision(boundary, signal, target, protection, blocked_entry)


def target_quantity_for_signal(
    *,
    signal: int,
    target_quantity: float,
    allowed_directions: AllowedDirections,
) -> float | None:
    signal = StrategySignal(signal).target_signal
    if signal == StrategySignal.HOLD:
        return None
    if signal == StrategySignal.FLAT:
        return 0.0
    if signal > 0:
        if allowed_directions == AllowedDirections.SHORT_ONLY:
            return 0.0
        return target_quantity
    if allowed_directions == AllowedDirections.LONG_ONLY:
        return 0.0
    return -target_quantity
