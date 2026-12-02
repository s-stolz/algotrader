"""True vectorized bar-mode backtest engine."""

from __future__ import annotations

from typing import Dict

import numpy as np
import pandas as pd
from domain.enums import (
    AllowedDirections,
    BacktestEngine,
    DataGranularity,
    ExitReason,
    FillTiming,
    OrderSide,
    PriceSource,
    SignalTiming,
    StrategySignal,
    TradeAccountingPolicy,
)
from domain.progress import report_progress
from domain.types import (
    BacktestRequest,
    BacktestResult,
    ExecutionArrayBundle,
    FeatureMatrix,
    Fill,
    ProtectiveExitSpec,
    SignalMatrix,
)
from execution.fills import (
    FillGenerationResult,
    generate_fills_from_targets,
    generate_fills_from_targets_with_protective_exits,
)
from execution.portfolio import build_equity_curve
from execution.trades import build_trades_from_fills
from reporting.metrics import compute_metrics
from strategies.base import StrategyDefinition

REQUIRED_BAR_COLUMNS = {
    "timestamp_ms",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
}


def run_vectorized_backtest(
    *,
    request: BacktestRequest,
    bars: pd.DataFrame,
    strategy: StrategyDefinition,
    execution_bars: pd.DataFrame | None = None,
) -> BacktestResult:
    """Run a vectorized bar backtest for one symbol."""
    if request.execution.execution_mode == "orders":
        from data.order_inputs import prepare_order_inputs

        from engines.order_vectorized import run_order_vectorized

        featured, minutes = prepare_order_inputs(
            request=request, bars=bars, strategy=strategy, execution_bars=execution_bars
        )
        return run_order_vectorized(
            request=request, strategy_bars=featured, execution_bars=minutes, strategy=strategy
        )
    if strategy.order_model is not None:
        raise ValueError("Order strategies require execution_mode=orders")

    _validate_vectorized_request(request)
    daily_controls = (
        request.execution.daily_schedule is not None
        or request.execution.max_entries_per_day is not None
    )
    if daily_controls and strategy.bar_model is None:
        raise ValueError("Daily execution controls require a declarative bar strategy")

    symbol = request.symbols[0]
    normalized = _normalize_bars(bars=bars, symbol=symbol)

    report_progress("simulating")
    feature_matrix = _build_feature_matrix(normalized)
    model = strategy.bar_model
    has_position_rules = model is not None and model.position_rules is not None
    signal_matrix = None
    if model is not None and has_position_rules:
        signal_matrix = model.build_signals(
            feature_matrix, allowed_directions=request.execution.allowed_directions
        )
        # The preceding completed candle supplies crossover context only.
        first = int(normalized["timestamp_ms"].searchsorted(request.start_ms))
        if first:
            normalized = normalized.iloc[first:]
            signal_matrix = SignalMatrix(
                signal_matrix.timestamp_ms[first:],
                {symbol: signal_matrix.signals_by_symbol[symbol][first:]},
            )
        # Protective exits, schedule actions and pending fills can change exposure.
        # Supply each decision's candidate target; the matcher checks its side at close.
        actions = np.asarray(signal_matrix.signals_by_symbol[symbol])
        long_actions = [
            action for action in StrategySignal if action.target_signal == StrategySignal.LONG
        ]
        short_actions = [
            action for action in StrategySignal if action.target_signal == StrategySignal.SHORT
        ]
        quantities = model.target_quantity * (
            np.isin(actions, long_actions).astype(float)
            - np.isin(actions, short_actions).astype(float)
        )
        execution_targets = strategy.transform_targets(
            ExecutionArrayBundle(signal_matrix.timestamp_ms, {symbol: quantities.tolist()})
        )
    else:
        execution_targets = strategy.build_execution_targets(
            feature_matrix, allowed_directions=request.execution.allowed_directions
        )
    timestamp_ms = normalized["timestamp_ms"].to_numpy(dtype="int64")
    target_values = _extract_target_values(
        execution_targets=execution_targets,
        symbol=symbol,
        expected_size=timestamp_ms.size,
        allowed_directions=request.execution.allowed_directions,
    )

    open_prices = normalized["open"].to_numpy(dtype="float64")
    high_prices = normalized["high"].to_numpy(dtype="float64")
    low_prices = normalized["low"].to_numpy(dtype="float64")
    close_prices = normalized["close"].to_numpy(dtype="float64")

    if (
        strategy.bar_model
        and strategy.bar_model.feature_protection
        and request.execution.sizing is None
    ):
        raise ValueError("Feature-based protection requires Setup sizing")
    if request.execution.sizing is not None:
        from data.order_bars import close_timestamps
        from execution.target_arrays import TargetExecutionArrays

        from engines.sized_targets_vectorized import run_sized_targets

        signals = signal_matrix or strategy.require_v1_parity_model().build_signals(
            feature_matrix, allowed_directions=request.execution.allowed_directions
        )
        signal_values = _extract_signal_values(
            signal_matrix=signals, symbol=symbol, expected_size=timestamp_ms.size
        )
        return run_sized_targets(
            request,
            strategy,
            TargetExecutionArrays(
                timestamp_ms,
                np.column_stack((open_prices, high_prices, low_prices, close_prices)),
                signal_values,
                np.asarray(close_timestamps(normalized, request.timeframe), dtype=np.int64),
                target_values,
                (
                    normalized[model.feature_protection.feature].to_numpy(dtype=float)
                    if model and model.feature_protection
                    else None
                ),
            ),
        )

    protective_exit = _protective_exit_for_strategy(strategy)
    if (daily_controls or has_position_rules) and protective_exit is None:
        protective_exit = ProtectiveExitSpec()
    if protective_exit is None:
        fill_result = generate_fills_from_targets(
            symbol=symbol,
            timestamp_ms=timestamp_ms,
            open_prices=open_prices,
            target_quantity=target_values,
            gap_policy=request.execution.gap_policy,
            slippage_bps=float(request.execution.slippage_bps),
            commission=request.execution.commission,
            quotes=request.execution.quotes,
        )
    else:
        signal_matrix = signal_matrix or strategy.require_v1_parity_model().build_signals(
            feature_matrix, allowed_directions=request.execution.allowed_directions
        )
        signal_values = _extract_signal_values(
            signal_matrix=signal_matrix,
            symbol=symbol,
            expected_size=timestamp_ms.size,
        )
        fill_result = generate_fills_from_targets_with_protective_exits(
            symbol=symbol,
            timestamp_ms=timestamp_ms,
            open_prices=open_prices,
            high_prices=high_prices,
            low_prices=low_prices,
            target_quantity=target_values,
            signal_values=signal_values,
            reset_target_on_expiry=has_position_rules,
            stop_loss_pct=protective_exit.stop_loss_pct,
            take_profit_pct=protective_exit.take_profit_pct,
            daily_schedule=request.execution.daily_schedule,
            max_entries_per_day=request.execution.max_entries_per_day,
            intrabar_exit_policy=request.execution.intrabar_exit_policy,
            gap_policy=request.execution.gap_policy,
            slippage_bps=float(request.execution.slippage_bps),
            commission=request.execution.commission,
            quotes=request.execution.quotes,
        )

    report_progress("calculating_results")
    equity_curve = build_equity_curve(
        symbol=symbol,
        timestamp_ms=timestamp_ms,
        close_prices=close_prices,
        executed_delta=fill_result.executed_delta,
        executed_notional=fill_result.executed_notional,
        executed_fees=fill_result.executed_fees,
        initial_capital=request.initial_capital,
    )

    trades = build_trades_from_fills(fill_result.fills)
    metrics = compute_metrics(equity_curve=equity_curve, trades=trades)

    return BacktestResult(
        request=request,
        fills=fill_result.fills,
        trades=trades,
        equity_curve=equity_curve,
        metrics=metrics,
        diagnostics=_build_diagnostics(
            request=request,
            strategy=strategy,
            normalized=normalized,
            symbol=symbol,
            fill_result=fill_result,
        ),
    )


def _validate_vectorized_request(request: BacktestRequest) -> None:
    execution = request.execution
    constraints = (
        (
            request.engine == BacktestEngine.VECTORIZED,
            "Vectorized engine requires engine=vectorized",
        ),
        (
            request.data_granularity == DataGranularity.BAR,
            "Vectorized engine supports bar data only",
        ),
        (
            len(request.symbols) == 1,
            "Vectorized engine supports exactly one symbol per run",
        ),
        (
            execution.signal_timing == SignalTiming.CLOSE,
            "Vectorized M3 baseline supports signal_timing=close only",
        ),
        (
            execution.fill_timing == FillTiming.NEXT_OPEN,
            "Vectorized M3 baseline supports fill_timing=next_open only",
        ),
        (
            execution.price_source == PriceSource.OPEN,
            "Vectorized M3 baseline supports price_source=open only",
        ),
        (
            not execution.allow_partial_fills,
            "Vectorized M3 baseline does not support allow_partial_fills=True",
        ),
        (
            execution.trade_accounting_policy == TradeAccountingPolicy.AVERAGE_COST,
            "Vectorized M3 baseline supports trade_accounting_policy=average_cost only",
        ),
    )
    for is_valid, message in constraints:
        if not is_valid:
            raise ValueError(message)


def _extract_target_values(
    *,
    execution_targets: ExecutionArrayBundle,
    symbol: str,
    expected_size: int,
    allowed_directions: AllowedDirections,
) -> np.ndarray:
    target = execution_targets.target_quantity_by_symbol.get(symbol)
    if target is None:
        raise ValueError(f"Strategy did not produce execution targets for symbol {symbol}")

    target_values = np.asarray(target, dtype=np.float64)
    if target_values.size != expected_size:
        raise ValueError(
            f"Strategy target quantity length must match executable bar count for symbol {symbol}"
        )
    if not np.isfinite(target_values).all():
        raise ValueError(f"Strategy produced non-finite target quantities for symbol {symbol}")
    if allowed_directions == AllowedDirections.LONG_ONLY and np.any(target_values < 0.0):
        raise ValueError(
            "Vectorized engine allowed_directions=long_only requires non-negative "
            f"target quantities for symbol {symbol}"
        )
    if allowed_directions == AllowedDirections.SHORT_ONLY and np.any(target_values > 0.0):
        raise ValueError(
            "Vectorized engine allowed_directions=short_only requires non-positive "
            f"target quantities for symbol {symbol}"
        )
    return target_values


def _extract_signal_values(
    *,
    signal_matrix: SignalMatrix,
    symbol: str,
    expected_size: int,
) -> np.ndarray:
    signals = signal_matrix.signals_by_symbol.get(symbol)
    if signals is None:
        raise ValueError(f"Strategy did not produce signals for symbol {symbol}")

    signal_values = np.asarray(signals, dtype=np.int64)
    if signal_values.size != expected_size:
        raise ValueError(
            f"Strategy signal length must match executable bar count for symbol {symbol}"
        )
    return signal_values


def _protective_exit_for_strategy(strategy: StrategyDefinition) -> ProtectiveExitSpec | None:
    if strategy.bar_model is None:
        return None
    protective_exit = strategy.bar_model.protective_exit
    if protective_exit.stop_loss_pct is None and protective_exit.take_profit_pct is None:
        return None
    return protective_exit


def _build_diagnostics(
    *,
    request: BacktestRequest,
    strategy: StrategyDefinition,
    normalized: pd.DataFrame,
    symbol: str,
    fill_result: FillGenerationResult,
) -> dict[str, float | int | str]:
    return {
        "engine": "vectorized",
        "bars": int(len(normalized)),
        "symbol": symbol,
        "strategy_id": strategy.strategy_id,
        "fill_timing": request.execution.fill_timing.value,
        "gap_policy": request.execution.gap_policy.value,
        "intrabar_exit_policy": request.execution.intrabar_exit_policy.value,
        "commission_bps": float(request.execution.commission_bps),
        "slippage_bps": float(request.execution.slippage_bps),
        "total_fees": float(fill_result.executed_fees.sum()),
        "total_slippage_cost": float(fill_result.total_slippage_cost),
        "stop_loss_exit_count": _exit_fill_count(
            fills=fill_result.fills,
            exit_reason=ExitReason.STOP_LOSS,
        ),
        "take_profit_exit_count": _exit_fill_count(
            fills=fill_result.fills,
            exit_reason=ExitReason.TAKE_PROFIT,
        ),
        "signal_exit_count": _signal_exit_fill_count(fill_result.fills),
        "intrabar_ambiguous_bar_count": int(fill_result.intrabar_ambiguous_bar_count),
        "invalid_open_count": int(fill_result.invalid_open_count),
        "deferred_delta_count": int(fill_result.deferred_delta_count),
        "expired_delta_count": int(fill_result.expired_delta_count),
        "executed_deferred_count": int(fill_result.executed_deferred_count),
        "tail_expired_delta_count": int(fill_result.tail_expired_delta_count),
    }


def _exit_fill_count(*, fills: list[Fill], exit_reason: ExitReason) -> int:
    return _position_reducing_fill_count(
        fills=fills,
        exit_reasons={exit_reason},
    )


def _signal_exit_fill_count(fills: list[Fill]) -> int:
    return _position_reducing_fill_count(
        fills=fills,
        exit_reasons={None, ExitReason.SIGNAL},
    )


def _position_reducing_fill_count(
    *,
    fills: list[Fill],
    exit_reasons: set[ExitReason | None],
) -> int:
    position = 0.0
    count = 0
    for fill in fills:
        quantity = float(fill.quantity)
        if quantity <= 0.0:
            continue

        signed_delta = quantity if fill.side == OrderSide.BUY else -quantity
        if _same_direction(position, -signed_delta) and fill.exit_reason in exit_reasons:
            count += 1
        position += signed_delta
    return count


def _same_direction(left: float, right: float) -> bool:
    return (left > 0.0 and right > 0.0) or (left < 0.0 and right < 0.0)


def _normalize_bars(*, bars: pd.DataFrame, symbol: str) -> pd.DataFrame:
    missing_columns = REQUIRED_BAR_COLUMNS - set(bars.columns)
    if missing_columns:
        missing = ", ".join(sorted(missing_columns))
        raise ValueError(f"bars is missing required columns: {missing}")

    filtered = bars.loc[bars["symbol"] == symbol].copy()
    if filtered.empty:
        raise ValueError(f"No bars found for symbol {symbol}")

    filtered = filtered.sort_values("timestamp_ms")
    filtered = filtered.reset_index(drop=True)

    return filtered


def _build_feature_matrix(bars: pd.DataFrame) -> FeatureMatrix:
    symbol = str(bars["symbol"].iloc[0])

    feature_columns = [col for col in bars.columns if col not in {"timestamp_ms", "symbol"}]
    features: Dict[str, Dict[str, list[float]]] = {
        symbol: {col: bars[col].astype(float).to_list() for col in feature_columns}
    }

    return FeatureMatrix(
        timestamp_ms=bars["timestamp_ms"].astype(int).to_list(),
        features_by_symbol=features,
    )
