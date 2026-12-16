"""Explicit opening and closing conditions for long and short positions."""

from dataclasses import dataclass
from itertools import product
from typing import Mapping, Sequence

import numpy as np
from domain.enums import AllowedDirections, StrategySignal

from strategies.conditions import ConditionRule


def _resolve_action(
    open_long: bool, close_long: bool, open_short: bool, close_short: bool
) -> StrategySignal:
    # Exits win conflicts on their own side. Conflicting entries cannot choose a side.
    long_entry = open_long and not close_long
    short_entry = open_short and not close_short
    if long_entry and not short_entry:
        return StrategySignal.LONG if close_short else StrategySignal.OPEN_LONG
    if short_entry and not long_entry:
        return StrategySignal.SHORT if close_long else StrategySignal.OPEN_SHORT
    if close_long and close_short:
        return StrategySignal.FLAT
    if close_long:
        return StrategySignal.CLOSE_LONG
    if close_short:
        return StrategySignal.CLOSE_SHORT
    return StrategySignal.HOLD


# Index the same four boolean decisions for an entire array of candles.
_ACTIONS = np.array(
    [_resolve_action(*flags) for flags in product((False, True), repeat=4)]
).reshape(2, 2, 2, 2)


@dataclass(frozen=True)
class PositionRules:
    """Each nonempty tuple is one action. All of its conditions must match."""

    open_long: tuple[ConditionRule, ...] = ()
    close_long: tuple[ConditionRule, ...] = ()
    open_short: tuple[ConditionRule, ...] = ()
    close_short: tuple[ConditionRule, ...] = ()

    def evaluate_vectorized(
        self, features: Mapping[str, Sequence[float]], count: int, directions: AllowedDirections
    ) -> np.ndarray:
        def matches(rules: tuple[ConditionRule, ...]) -> np.ndarray:
            result = np.full(count, bool(rules))
            for condition in rules:
                mask = condition.evaluate_vectorized(features)
                if mask.shape != (count,):
                    raise ValueError("condition result length must match feature timestamp length")
                result &= mask
            return result

        available = np.asarray(features.get("indicators_available", np.ones(count))) == 1
        masks = (
            matches(self.open_long) & available & (directions != AllowedDirections.SHORT_ONLY),
            matches(self.close_long),
            matches(self.open_short) & available & (directions != AllowedDirections.LONG_ONLY),
            matches(self.close_short),
        )
        return _ACTIONS[tuple(mask.astype(np.intp) for mask in masks)]

    def evaluate_sequential(
        self,
        previous: Mapping[str, float] | None,
        current: Mapping[str, float],
        directions: AllowedDirections,
    ) -> StrategySignal:
        def matches(rules: tuple[ConditionRule, ...]) -> bool:
            return bool(rules) and all(
                rule.evaluate_sequential(previous=previous, current=current) for rule in rules
            )

        available = current.get("indicators_available", 1.0) == 1
        return _resolve_action(
            available and directions != AllowedDirections.SHORT_ONLY and matches(self.open_long),
            matches(self.close_long),
            available and directions != AllowedDirections.LONG_ONLY and matches(self.open_short),
            matches(self.close_short),
        )
