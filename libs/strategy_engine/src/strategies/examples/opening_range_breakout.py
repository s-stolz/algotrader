"""Trade the first break of a completed session opening range."""

import re
from typing import Annotated, Mapping, Sequence

import numpy as np
from domain.enums import OrderSide
from domain.orders import OrderAction, OrderCommand, OrderProtection, StopMarketOrder
from domain.types import FeatureMatrix

from strategies.base import BarStrategyModel, IndicatorFeatureRequirement, StrategyDefinition
from strategies.orders import OrderStrategyModel
from strategies.registry import ParameterInfo, register_strategy, reject_combination


def _validate_session(parameters: Mapping[str, object]) -> None:
    for name in ("start_time", "end_time", "close_time"):
        value = parameters[name]
        if not isinstance(value, str) or not re.fullmatch(
            r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value
        ):
            reject_combination(name, message="Enter a UTC time in HH:MM format")
    if (
        not str(parameters["start_time"])
        < str(parameters["end_time"])
        < _cutoff(str(parameters["close_time"]))
    ):
        reject_combination(
            "start_time",
            "end_time",
            "close_time",
            message="Range start, range end, and session cutoff must be in increasing order",
        )


def _cutoff(clock: str) -> str:
    return "24:00" if clock == "00:00" else clock


@register_strategy(
    "opening_range_breakout",
    2,
    display_name="Opening Range Breakout",
    execution_mode="orders",
    provides=("stop_loss", "take_profit"),
    validator=_validate_session,
)
def build_opening_range_breakout(
    *,
    start_time: Annotated[
        str, ParameterInfo(display_name="Range start (UTC)", input_format="time")
    ] = "09:30",
    end_time: Annotated[
        str, ParameterInfo(display_name="Range end (UTC)", input_format="time")
    ] = "10:00",
    close_time: Annotated[
        str,
        ParameterInfo(
            display_name="Session cutoff (UTC)",
            input_format="time",
            description=(
                "Pending entries expire at this time. With Strategy-provided take profit, an open "
                "trade closes at the first executable open at or after the cutoff. Midnight "
                "means the end of the session day."
            ),
        ),
    ] = "16:00",
) -> StrategyDefinition:
    """Trade one tick outside the UTC opening range. The Strategy-provided stop uses the
    opposite edge. Strategy-provided take profit exits at the session cutoff.
    """
    _validate_session(dict(start_time=start_time, end_time=end_time, close_time=close_time))
    parameters = dict(
        start_time=start_time,
        end_time=end_time,
        extension_end_time=_cutoff(close_time),
        timezone="UTC",
    )
    outputs = ("range_high", "range_low", "range_end_ms", "extension_end_ms")

    def entries(boundary: int, high: float, low: float, cutoff: float) -> list[OrderCommand]:
        if not 0 < low <= high or not np.isfinite([high, cutoff]).all():
            return []
        group = f"opening-range:{boundary}"
        commands = []
        for side, edge, stop in ((OrderSide.BUY, high, low), (OrderSide.SELL, low, high)):
            key = f"{group}:{side.value}"
            order = StopMarketOrder(
                key,
                side,
                edge,
                1,
                price_offset_ticks=1,
                oco_group=group,
                only_when_flat=True,
                expires_at_ms=int(cutoff),
                protection=OrderProtection(stop_price=stop),
                strategy_exit_at_ms=int(cutoff),
            )
            commands.append(OrderCommand(boundary, OrderAction.SUBMIT, key, order))
        return commands

    def arrays(features: FeatureMatrix, boundaries: Sequence[int]) -> list[OrderCommand]:
        values = next(iter(features.features_by_symbol.values()))
        completed = np.flatnonzero(np.asarray(boundaries) == values["range_end_ms"])
        return [
            command
            for i in completed.tolist()
            for command in entries(
                boundaries[i],
                values["range_high"][i],
                values["range_low"][i],
                values["extension_end_ms"][i],
            )
        ]

    def sequential(
        boundary: int, previous: Mapping[str, float] | None, current: Mapping[str, float]
    ) -> list[OrderCommand]:
        if boundary != current["range_end_ms"]:
            return []
        return entries(
            boundary, current["range_high"], current["range_low"], current["extension_end_ms"]
        )

    model = BarStrategyModel((), ())
    return StrategyDefinition(
        strategy_id="opening_range_breakout",
        feature_specs=outputs,
        indicator_requirements=tuple(
            IndicatorFeatureRequirement(key, "opening_range", key, parameters) for key in outputs
        ),
        decision_model=model.build_signals,
        position_builder=model.build_positions,
        order_model=OrderStrategyModel(
            arrays, sequential, requires_min_move=True, evaluate_at_run_start=True
        ),
    )
