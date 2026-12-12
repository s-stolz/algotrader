"""RSI momentum entries with fixed, fill-relative Wilder ATR exits."""

from typing import Annotated, Mapping

from strategies.base import (
    BarStrategyModel,
    FeatureProtection,
    IndicatorFeatureRequirement,
    StrategyDefinition,
)
from strategies.conditions import ConditionRule
from strategies.position_rules import PositionRules
from strategies.registry import ParameterInfo, register_strategy, reject_combination


def _validate_thresholds(parameters: Mapping[str, object]) -> None:
    lower, upper = parameters["rsi_lower"], parameters["rsi_upper"]
    if isinstance(lower, (int, float)) and isinstance(upper, (int, float)) and lower >= upper:
        reject_combination(
            "rsi_lower", "rsi_upper", message="Lower RSI threshold must be below upper threshold"
        )


@register_strategy(
    "rsi_momentum",
    1,
    display_name="RSI Momentum with ATR Exits",
    provides=("stop_loss", "take_profit"),
    validator=_validate_thresholds,
)
def build_rsi_momentum(
    *,
    rsi_period: Annotated[int, ParameterInfo(minimum=1)] = 14,
    rsi_upper: Annotated[
        float, ParameterInfo(minimum=0, maximum=100, exclusive_minimum=True, exclusive_maximum=True)
    ] = 70.0,
    rsi_lower: Annotated[
        float, ParameterInfo(minimum=0, maximum=100, exclusive_minimum=True, exclusive_maximum=True)
    ] = 30.0,
    atr_period: Annotated[int, ParameterInfo(minimum=1)] = 14,
    atr_stop_multiple: Annotated[
        float,
        ParameterInfo(
            minimum=0,
            exclusive_minimum=True,
            description="ATR multiplier used by both Strategy-provided exits.",
        ),
    ] = 2.0,
    target_multiple: Annotated[
        float,
        ParameterInfo(
            minimum=0,
            exclusive_minimum=True,
            purpose="take_profit",
            display_name="Target multiple of ATR stop distance",
        ),
    ] = 2.0,
) -> StrategyDefinition:
    if any(type(n) is not int or n < 1 for n in (rsi_period, atr_period)):
        raise ValueError("Indicator periods must be positive integers")
    if not 0 < rsi_lower < rsi_upper < 100:
        raise ValueError("RSI thresholds must satisfy 0 < lower < upper < 100")
    ready = ConditionRule.above("atr", 0)
    model = BarStrategyModel.from_position_rules(
        PositionRules(
            open_long=(ConditionRule.crossover("rsi", rsi_upper), ready),
            open_short=(ConditionRule.crossunder("rsi", rsi_lower), ready),
        ),
        feature_protection=FeatureProtection("atr", atr_stop_multiple, target_multiple),
    )
    return StrategyDefinition(
        strategy_id="rsi_momentum",
        feature_specs=("rsi", "atr"),
        bar_model=model,
        decision_model=model.build_signals,
        position_builder=model.build_positions,
        indicator_requirements=(
            IndicatorFeatureRequirement(
                "rsi", "rsi", "rsi", {"length": rsi_period, "source": "close"}
            ),
            IndicatorFeatureRequirement("atr", "atr", "atr", {"length": atr_period}),
        ),
        metadata={"warmup_bars": max(rsi_period + 1, atr_period)},
    )
