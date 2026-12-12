"""Strategy contracts shared by engine implementations."""

import math
from collections.abc import Mapping as MappingABC
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from domain.enums import AllowedDirections, StrategySignal
from domain.orders import OrderProtection
from domain.types import ExecutionArrayBundle, FeatureMatrix, ProtectiveExitSpec, SignalMatrix

from strategies.conditions import ConditionRule
from strategies.orders import OrderStrategyModel
from strategies.position_rules import PositionRules

DecisionModel = Callable[[FeatureMatrix], SignalMatrix]
PositionBuilder = Callable[[SignalMatrix], ExecutionArrayBundle]
ExecutionTransformer = Callable[[ExecutionArrayBundle], ExecutionArrayBundle]


@dataclass(frozen=True)
class IndicatorFeatureRequirement:
    feature_name: str
    indicator_id: str
    output_key: str | None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    output_asset: str | None = None
    capture_at_utc_minute: int | None = None
    output_key_by_symbol: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_capture_minute(self.capture_at_utc_minute)
        object.__setattr__(
            self,
            "output_key_by_symbol",
            _validate_output_keys(self.output_key_by_symbol, self.output_key),
        )
        if not isinstance(self.feature_name, str):
            raise ValueError(
                "indicator feature requirement feature_name must be a non-empty string"
            )
        feature_name = self.feature_name.strip()
        if not feature_name:
            raise ValueError("indicator feature requirement feature_name must be non-empty")
        if feature_name == "indicators_available":
            raise ValueError("indicators_available is reserved for feature availability")

        if not isinstance(self.indicator_id, str):
            raise ValueError(
                "indicator feature requirement indicator_id must be a non-empty string"
            )
        indicator_id = self.indicator_id.strip()
        if not indicator_id:
            raise ValueError("indicator feature requirement indicator_id must be non-empty")

        if self.output_key is not None and not isinstance(self.output_key, str):
            raise ValueError("indicator feature requirement output_key must be a string or None")
        output_key = None if self.output_key is None else self.output_key.strip()
        if output_key == "":
            raise ValueError("indicator feature requirement output_key must be non-empty")

        if not isinstance(self.parameters, MappingABC):
            raise ValueError("indicator feature requirement parameters must be a mapping")
        if self.output_asset is not None and (
            not isinstance(self.output_asset, str) or not self.output_asset.strip()
        ):
            raise ValueError("indicator feature requirement output_asset must be non-empty")

        object.__setattr__(self, "feature_name", feature_name)
        object.__setattr__(self, "indicator_id", indicator_id)
        object.__setattr__(self, "output_key", output_key)
        object.__setattr__(self, "parameters", dict(self.parameters))
        object.__setattr__(
            self, "output_asset", None if self.output_asset is None else self.output_asset.strip()
        )

    def resolve_output_key(self, symbol: str) -> str | None:
        if not self.output_key_by_symbol:
            return self.output_key
        if symbol not in self.output_key_by_symbol:
            raise ValueError(
                f"Feature {self.feature_name!r} has no output configured for symbol {symbol!r}"
            )
        return self.output_key_by_symbol[symbol]


@dataclass(frozen=True)
class FeatureProtection:
    """Distances frozen at the signal close, anchored to the entry fill."""

    feature: str
    stop_multiple: float
    target_multiple: float

    def __post_init__(self) -> None:
        if not all(math.isfinite(n) and n > 0 for n in (self.stop_multiple, self.target_multiple)):
            raise ValueError("Protection multiples must be finite and positive")

    def at_close(self, value: float) -> OrderProtection:
        distance = value * self.stop_multiple
        return OrderProtection(
            stop_loss_distance=distance, take_profit_distance=distance * self.target_multiple
        )


@dataclass(frozen=True)
class BarStrategyModel:
    entry_conditions: Tuple[ConditionRule, ...]
    exit_conditions: Tuple[ConditionRule, ...]
    target_quantity: float = 1.0
    protective_exit: ProtectiveExitSpec = field(default_factory=ProtectiveExitSpec)

    entry_filters: Tuple[ConditionRule, ...] = field(default_factory=tuple)
    exit_filters: Tuple[ConditionRule, ...] = field(default_factory=tuple)
    flat_conditions: Tuple[ConditionRule, ...] = field(default_factory=tuple)

    position_rules: PositionRules | None = None
    feature_protection: FeatureProtection | None = None

    @classmethod
    def from_position_rules(
        cls,
        rules: PositionRules,
        *,
        target_quantity: float = 1.0,
        protective_exit: ProtectiveExitSpec = ProtectiveExitSpec(),
        feature_protection: FeatureProtection | None = None,
    ) -> "BarStrategyModel":
        return cls(
            (),
            (),
            target_quantity,
            protective_exit,
            position_rules=rules,
            feature_protection=feature_protection,
        )

    def __post_init__(self) -> None:
        if self.position_rules is not None and any(
            (self.entry_conditions, self.exit_conditions, self.entry_filters, self.exit_filters)
        ):
            raise ValueError("Choose position rules or directional conditions and filters")
        if not math.isfinite(float(self.target_quantity)) or float(self.target_quantity) <= 0.0:
            raise ValueError("bar strategy target_quantity must be positive and finite")
        if not isinstance(self.protective_exit, ProtectiveExitSpec):
            raise ValueError("bar strategy protective_exit must be a ProtectiveExitSpec")

        object.__setattr__(self, "entry_conditions", tuple(self.entry_conditions))
        object.__setattr__(self, "exit_conditions", tuple(self.exit_conditions))
        object.__setattr__(self, "entry_filters", tuple(self.entry_filters))
        object.__setattr__(self, "exit_filters", tuple(self.exit_filters))
        object.__setattr__(self, "flat_conditions", tuple(self.flat_conditions))
        object.__setattr__(self, "target_quantity", float(self.target_quantity))

    def build_signals(
        self,
        features: FeatureMatrix,
        *,
        allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    ) -> SignalMatrix:
        signals_by_symbol: dict[str, list[int]] = {}

        for symbol, feature_map in features.features_by_symbol.items():
            if self.position_rules is not None:
                signal = self.position_rules.evaluate_vectorized(
                    feature_map, len(features.timestamp_ms), allowed_directions
                )
            else:
                signal = self._evaluate_directional_signals(
                    feature_map, len(features.timestamp_ms), allowed_directions
                )
            flatten = _combine_condition_masks(
                conditions=self.flat_conditions,
                feature_map=feature_map,
                expected_size=len(features.timestamp_ms),
            )
            signal[flatten] = StrategySignal.FLAT
            signals_by_symbol[symbol] = signal.tolist()

        return SignalMatrix(
            timestamp_ms=features.timestamp_ms,
            signals_by_symbol=signals_by_symbol,
        )

    def _evaluate_directional_signals(
        self,
        feature_map: Mapping[str, Sequence[float]],
        count: int,
        allowed_directions: AllowedDirections,
    ) -> np.ndarray:
        entries = _combine_condition_masks(
            conditions=self.entry_conditions,
            feature_map=feature_map,
            expected_size=count,
        )
        exits = _combine_condition_masks(
            conditions=self.exit_conditions,
            feature_map=feature_map,
            expected_size=count,
        )

        for condition in self.entry_filters:
            entries &= condition.evaluate_vectorized(feature_map)
        for condition in self.exit_filters:
            exits &= condition.evaluate_vectorized(feature_map)

        available = (
            np.asarray(feature_map.get("indicators_available", np.ones(len(entries)))) == 1.0
        )
        if allowed_directions != AllowedDirections.SHORT_ONLY:
            entries &= available
        if allowed_directions != AllowedDirections.LONG_ONLY:
            exits &= available
        signal = np.zeros(count, dtype=np.int64)
        signal[entries] = 1
        signal[exits] = -1
        return signal

    def build_positions(
        self,
        signals: SignalMatrix,
        *,
        allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    ) -> ExecutionArrayBundle:
        allowed_directions = AllowedDirections(allowed_directions)
        target_by_symbol: dict[str, list[float]] = {}

        for symbol, raw_signals in signals.signals_by_symbol.items():
            signal_arr = np.asarray(raw_signals, dtype=np.int64)
            if self.position_rules is not None:
                signal_arr = _resolve_position_signals(signal_arr, allowed_directions)
            target = np.full(signal_arr.shape[0], np.nan, dtype=np.float64)
            if allowed_directions == AllowedDirections.LONG_ONLY:
                target[signal_arr > 0] = self.target_quantity
                target[signal_arr < 0] = 0.0
            elif allowed_directions == AllowedDirections.SHORT_ONLY:
                target[signal_arr > 0] = 0.0
                target[signal_arr < 0] = -self.target_quantity
            else:
                target[signal_arr > 0] = self.target_quantity
                target[signal_arr < 0] = -self.target_quantity

            target[signal_arr == StrategySignal.FLAT] = 0.0

            target_series = pd.Series(target, dtype=np.float64).ffill().fillna(0.0)
            target_by_symbol[symbol] = np.asarray(target_series, dtype=np.float64).tolist()

        return ExecutionArrayBundle(
            timestamp_ms=signals.timestamp_ms,
            target_quantity_by_symbol=target_by_symbol,
        )

    def build_execution_targets(
        self,
        features: FeatureMatrix,
        *,
        allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    ) -> ExecutionArrayBundle:
        return self.build_positions(
            self.build_signals(features, allowed_directions=allowed_directions),
            allowed_directions=allowed_directions,
        )

    def evaluate_sequential_signal(
        self,
        *,
        previous: Mapping[str, float] | None,
        current: Mapping[str, float],
        allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    ) -> int:
        if any(
            condition.evaluate_sequential(previous=previous, current=current)
            for condition in self.flat_conditions
        ):
            return StrategySignal.FLAT
        if self.position_rules is not None:
            return self.position_rules.evaluate_sequential(previous, current, allowed_directions)
        available = current.get("indicators_available", 1.0) == 1.0
        if (
            (available or allowed_directions == AllowedDirections.LONG_ONLY)
            and any(
                condition.evaluate_sequential(previous=previous, current=current)
                for condition in self.exit_conditions
            )
            and all(
                condition.evaluate_sequential(previous=previous, current=current)
                for condition in self.exit_filters
            )
        ):
            return -1
        if (
            (available or allowed_directions == AllowedDirections.SHORT_ONLY)
            and any(
                condition.evaluate_sequential(previous=previous, current=current)
                for condition in self.entry_conditions
            )
            and all(
                condition.evaluate_sequential(previous=previous, current=current)
                for condition in self.entry_filters
            )
        ):
            return 1
        return 0


@dataclass
class StrategyDefinition:
    strategy_id: str
    feature_specs: Tuple[str, ...]
    decision_model: DecisionModel
    position_builder: PositionBuilder
    indicator_requirements: Tuple[IndicatorFeatureRequirement, ...] = field(default_factory=tuple)
    bar_model: Optional[BarStrategyModel] = None
    sizing_model: Optional[ExecutionTransformer] = None
    risk_rules: Sequence[ExecutionTransformer] = field(default_factory=tuple)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    order_model: OrderStrategyModel | None = None
    provides_sizing: bool = True

    @property
    def is_v1_parity_compatible(self) -> bool:
        return self.bar_model is not None

    def require_v1_parity_model(self) -> BarStrategyModel:
        if self.bar_model is None:
            raise ValueError(
                f"Strategy '{self.strategy_id}' is callback-only and is not v1 parity-compatible"
            )
        return self.bar_model

    def build_execution_targets(
        self,
        features: FeatureMatrix,
        *,
        allowed_directions: AllowedDirections = AllowedDirections.LONG_AND_SHORT,
    ) -> ExecutionArrayBundle:
        """Evaluates vectorized strategy flow into execution target arrays."""
        if self.bar_model is not None:
            targets = self.bar_model.build_execution_targets(
                features,
                allowed_directions=allowed_directions,
            )
        else:
            signals = self.decision_model(features)
            targets = self.position_builder(signals)
        return self.transform_targets(targets)

    def transform_targets(self, targets: ExecutionArrayBundle) -> ExecutionArrayBundle:
        if self.sizing_model is not None:
            targets = self.sizing_model(targets)
        for risk_rule in self.risk_rules:
            targets = risk_rule(targets)
        return targets


def _resolve_position_signals(signals: np.ndarray, directions: AllowedDirections) -> np.ndarray:
    """Jump between target changes using candidate indices for each current position."""
    long, short, flat = StrategySignal.LONG, StrategySignal.SHORT, StrategySignal.FLAT
    if directions == AllowedDirections.LONG_ONLY:
        signals = np.where(signals == short, StrategySignal.CLOSE_LONG, signals)
        signals = np.where(signals == StrategySignal.OPEN_SHORT, StrategySignal.HOLD, signals)
    elif directions == AllowedDirections.SHORT_ONLY:
        signals = np.where(signals == long, StrategySignal.CLOSE_SHORT, signals)
        signals = np.where(signals == StrategySignal.OPEN_LONG, StrategySignal.HOLD, signals)
    transitions = {
        state: [
            action
            for action in StrategySignal
            if StrategySignal.applies(action, position) and action.target_signal != state
        ]
        for state, position in ((flat, 0), (long, 1), (short, -1))
    }
    candidates = {
        state: np.flatnonzero(np.isin(signals, actions)) for state, actions in transitions.items()
    }
    resolved = np.zeros_like(signals)
    state = flat
    start = 0
    while start < len(signals):
        indices = candidates[state]
        offset = np.searchsorted(indices, start)
        if offset == len(indices):
            break
        index = indices[offset]
        state = StrategySignal(signals[index]).target_signal
        resolved[index] = state
        start = index + 1
    return resolved


def _combine_condition_masks(
    *,
    conditions: Sequence[ConditionRule],
    feature_map: Mapping[str, Sequence[float]],
    expected_size: int,
) -> np.ndarray:
    if not conditions:
        return np.zeros(expected_size, dtype=np.bool_)

    combined = np.zeros(expected_size, dtype=np.bool_)
    for condition in conditions:
        mask = np.asarray(condition.evaluate_vectorized(feature_map), dtype=np.bool_)
        if mask.size != expected_size:
            raise ValueError(
                "condition result length must match feature timestamp length "
                f"for features {condition.left_feature}, {condition.right_feature}"
            )
        combined |= mask
    return combined


def _validate_capture_minute(value: int | None) -> None:
    if value is not None and (type(value) is not int or not 0 < value < 1440):
        raise ValueError("capture_at_utc_minute must be an integer between 1 and 1439")


def _validate_output_keys(values: Mapping[str, str], output_key: str | None) -> dict[str, str]:
    if not isinstance(values, MappingABC):
        raise ValueError("output_key_by_symbol must be a mapping")
    if values and output_key is not None:
        raise ValueError("Use output_key or output_key_by_symbol, not both")
    if any(
        not isinstance(value, str) or not value or value != value.strip()
        for pair in values.items()
        for value in pair
    ):
        raise ValueError("output_key_by_symbol keys and values must be non-empty trimmed strings")
    return dict(values)
