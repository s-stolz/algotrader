"""Trade MACD crosses with EMA and signal-line entry filters."""

from __future__ import annotations

import math
from typing import Annotated, Mapping

from strategies.base import (
    BarStrategyModel,
    IndicatorFeatureRequirement,
    ProtectiveExitSpec,
    StrategyDefinition,
)
from strategies.conditions import ConditionRule
from strategies.position_rules import PositionRules
from strategies.registry import ParameterInfo, register_strategy, reject_combination


def _validate_macd_parameters(parameters: Mapping[str, object]) -> None:
    fast = parameters["fast_window"]
    slow = parameters["slow_window"]
    if isinstance(fast, int) and isinstance(slow, int) and fast >= slow:
        reject_combination(
            "fast_window",
            "slow_window",
            message="Fast window must be smaller than slow window",
        )


@register_strategy(
    "macd_ema",
    3,
    display_name="MACD crossover with EMA filter",
    validator=_validate_macd_parameters,
)
def build_macd_ema_strategy(
    *,
    fast_window: Annotated[int, ParameterInfo(minimum=1)] = 12,
    slow_window: Annotated[int, ParameterInfo(minimum=1)] = 26,
    signal_window: Annotated[int, ParameterInfo(minimum=1)] = 9,
    ema_window: Annotated[int, ParameterInfo(minimum=1)] = 200,
    quantity: Annotated[float, ParameterInfo(minimum=0.0, exclusive_minimum=True)] = 1.0,
    stop_loss_pct: Annotated[
        float | None,
        ParameterInfo(minimum=0.0, maximum=100.0, exclusive_minimum=True, exclusive_maximum=True),
    ] = None,
    take_profit_pct: Annotated[
        float | None, ParameterInfo(minimum=0.0, exclusive_minimum=True)
    ] = None,
) -> StrategyDefinition:
    """On a cross, exit or reverse. Enter long above the EMA with signal below zero,
    or short below the EMA with signal above zero. Protective exits may close earlier.
    """
    for name, window in (
        ("fast_window", fast_window),
        ("slow_window", slow_window),
        ("signal_window", signal_window),
        ("ema_window", ema_window),
    ):
        if type(window) is not int or window <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if fast_window >= slow_window:
        raise ValueError("fast_window must be strictly smaller than slow_window")
    if (
        not isinstance(quantity, (int, float))
        or isinstance(quantity, bool)
        or not math.isfinite(float(quantity))
        or quantity <= 0.0
    ):
        raise ValueError("quantity must be positive and finite")

    macd_parameters = {
        "fast": fast_window,
        "slow": slow_window,
        "signal": signal_window,
        "source": "close",
    }
    requirements = (
        IndicatorFeatureRequirement("macd", "macd", "macd", macd_parameters),
        IndicatorFeatureRequirement("macd_signal", "macd", "signal", macd_parameters),
        IndicatorFeatureRequirement("ema", "ema", "ema", {"window": ema_window, "source": "close"}),
    )
    cross_up = ConditionRule.crossover("macd", "macd_signal")
    cross_down = ConditionRule.crossunder("macd", "macd_signal")
    bar_model = BarStrategyModel.from_position_rules(
        PositionRules(
            open_long=(
                cross_up,
                ConditionRule.above("close", "ema"),
                ConditionRule.below("macd_signal", 0),
            ),
            close_long=(cross_down,),
            open_short=(
                cross_down,
                ConditionRule.below("close", "ema"),
                ConditionRule.above("macd_signal", 0),
            ),
            close_short=(cross_up,),
        ),
        target_quantity=quantity,
        protective_exit=ProtectiveExitSpec(
            stop_loss_pct=stop_loss_pct,
            take_profit_pct=take_profit_pct,
        ),
    )
    return StrategyDefinition(
        strategy_id="macd_ema",
        feature_specs=("close", "macd", "macd_signal", "ema"),
        decision_model=bar_model.build_signals,
        position_builder=bar_model.build_positions,
        indicator_requirements=requirements,
        bar_model=bar_model,
        metadata={"warmup_bars": max(ema_window, slow_window + signal_window)},
    )
