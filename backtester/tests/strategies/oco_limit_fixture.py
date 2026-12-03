"""Two-sided, expiring OCO limits with partial profit taking."""

from typing import Mapping, Sequence

import numpy as np
from domain.enums import OrderSide
from domain.orders import LimitOrder, OrderAction, OrderCommand, OrderProtection, TakeProfitTier
from domain.types import FeatureMatrix
from strategies.base import BarStrategyModel, StrategyDefinition
from strategies.orders import OrderStrategyModel


def build_oco_limits(
    *,
    quantity: float = 1.0,
) -> StrategyDefinition:
    def commands(boundary: int, buy: float, sell: float) -> list[OrderCommand]:
        result = []
        group = f"entry:{boundary}"
        for side, price, direction in ((OrderSide.BUY, buy, 1), (OrderSide.SELL, sell, -1)):
            identity = f"{group}:{side.value}"
            protection = OrderProtection(
                stop_price=price * (1 - direction * 0.02),
                take_profits=(
                    TakeProfitTier(price * (1 + direction * 0.01), fraction=0.5),
                    TakeProfitTier(price * (1 + direction * 0.02), fraction=0.5),
                ),
            )
            order = LimitOrder(
                identity,
                side,
                float(price),
                quantity,
                expires_at_ms=boundary + 600_000,
                oco_group=group,
                protection=protection,
            )
            result.append(OrderCommand(boundary, OrderAction.SUBMIT, identity, order))
        return result

    def arrays(features: FeatureMatrix, boundaries: Sequence[int]) -> list[OrderCommand]:
        values = np.asarray(next(iter(features.features_by_symbol.values()))["close"], dtype=float)
        buy, sell = values * 0.99, values * 1.01
        return [
            command
            for boundary, low, high in zip(boundaries, buy, sell, strict=True)
            for command in commands(int(boundary), float(low), float(high))
        ]

    def sequential(
        boundary: int, previous: Mapping[str, float] | None, current: Mapping[str, float]
    ) -> list[OrderCommand]:
        return commands(
            boundary,
            current["close"] * 0.99,
            current["close"] * 1.01,
        )

    empty = BarStrategyModel((), (), quantity)
    return StrategyDefinition(
        strategy_id="oco_limits_fixture",
        feature_specs=("close",),
        decision_model=empty.build_signals,
        position_builder=empty.build_positions,
        order_model=OrderStrategyModel(arrays, sequential),
    )
