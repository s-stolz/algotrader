import unittest

from domain.enums import AllowedDirections, StrategySignal
from domain.types import FeatureMatrix, StrategyConfig
from indicator_engine.indicators.ema import EMA
from indicator_engine.indicators.macd import MACD
from strategies.examples.macd_ema import build_macd_ema_strategy
from strategies.registry import (
    InvalidParameterCombinationError,
    resolve_strategy,
    strategy_catalog,
    validate_parameters,
)
from strategy_engine.warmup import compute_required_warmup_bars


class TestMacdEmaStrategy(unittest.TestCase):
    def test_crossovers_apply_price_and_signal_line_entry_filters_in_both_runtimes(self) -> None:
        model = build_macd_ema_strategy().require_v1_parity_model()
        close_short = StrategySignal.CLOSE_SHORT
        close_long = StrategySignal.CLOSE_LONG
        for previous_gap, current_gap, signal, close, expected in (
            (-1, 1, -0.5, 11, 1),
            (-1, 1, -0.5, 9, close_short),
            (-1, 1, -0.5, 10, close_short),
            (-1, 1, 0.5, 11, close_short),
            (-1, 1, 0, 11, close_short),
            (1, -1, 0.5, 9, -1),
            (1, -1, 0.5, 11, close_long),
            (1, -1, 0.5, 10, close_long),
            (1, -1, -0.5, 9, close_long),
            (1, -1, 0, 9, close_long),
            (1, 2, -0.5, 11, 0),
            (-1, -2, 0.5, 9, 0),
            (0, 1, -0.5, 11, 1),
            (0, -1, 0.5, 9, -1),
            (-1, 1, -0.5, float("nan"), close_short),
        ):
            with self.subTest(previous_gap=previous_gap, gap=current_gap, line=signal, close=close):
                previous = {"macd": previous_gap, "macd_signal": 0.0, "close": 10.0, "ema": 10.0}
                current = {
                    "macd": signal + current_gap,
                    "macd_signal": signal,
                    "close": close,
                    "ema": 10.0,
                }
                features = FeatureMatrix(
                    timestamp_ms=[0, 1],
                    features_by_symbol={
                        "TEST": {key: [previous[key], current[key]] for key in current}
                    },
                )
                self.assertEqual(
                    model.build_signals(features).signals_by_symbol["TEST"], [0, expected]
                )
                self.assertEqual(
                    model.evaluate_sequential_signal(previous=previous, current=current), expected
                )
                self.assertEqual(
                    model.evaluate_sequential_signal(previous=None, current=current), 0
                )

    def test_opposite_cross_closes_or_reverses_in_each_direction_mode(self) -> None:
        strategy = build_macd_ema_strategy()
        features = FeatureMatrix(
            timestamp_ms=list(range(5)),
            features_by_symbol={
                "TEST": {
                    "macd": [-1.0, 1.0, -1.0, 1.0, -1.0],
                    "macd_signal": [-0.5, -0.5, 0.5, -0.5, 0.5],
                    "close": [10.0, 11.0, 11.0, 11.0, 9.0],
                    "ema": [10.0] * 5,
                }
            },
        )
        for direction, expected in (
            (AllowedDirections.LONG_AND_SHORT, [0.0, 1.0, 0.0, 1.0, -1.0]),
            (AllowedDirections.LONG_ONLY, [0.0, 1.0, 0.0, 1.0, 0.0]),
            (AllowedDirections.SHORT_ONLY, [0.0, 0.0, 0.0, 0.0, -1.0]),
        ):
            with self.subTest(direction=direction):
                targets = strategy.build_execution_targets(features, allowed_directions=direction)
                self.assertEqual(targets.target_quantity_by_symbol["TEST"], expected)

    def test_touch_and_recross_keeps_the_existing_side(self) -> None:
        strategy = build_macd_ema_strategy()
        for side in (1, -1):
            line = -0.5 * side
            features = FeatureMatrix(
                list(range(5)),
                {
                    "TEST": {
                        "macd": [line + gap * side for gap in (-1, 1, 0, 1, -1)],
                        "macd_signal": [line] * 5,
                        "close": [10, 10 + side, 10, 10, 10],
                        "ema": [10] * 5,
                    }
                },
            )
            targets = strategy.build_execution_targets(features)
            self.assertEqual(targets.target_quantity_by_symbol["TEST"], [0, side, side, side, 0])

    def test_catalog_defaults_validation_and_warmup(self) -> None:
        entry = next(item for item in strategy_catalog() if item["strategy_id"] == "macd_ema")
        self.assertEqual(entry["strategy_version"], 4)
        resolved = validate_parameters(StrategyConfig("macd_ema"))
        self.assertEqual(entry["provides"], [])
        self.assertEqual(
            set(resolved.parameters), {"ema_window", "fast_window", "slow_window", "signal_window"}
        )
        self.assertEqual(resolved.parameters["ema_window"], 200)
        plan = EMA.spec.plan_history(start_ms=0, params={"window": 200})
        self.assertEqual(
            compute_required_warmup_bars(resolve_strategy(resolved)), plan.predecessor_bars + 1
        )
        strategy = build_macd_ema_strategy(ema_window=3)
        macd_plan = MACD.spec.plan_history(start_ms=0, params={})
        self.assertEqual(compute_required_warmup_bars(strategy), macd_plan.predecessor_bars + 1)
        with self.assertRaises(InvalidParameterCombinationError) as caught:
            validate_parameters(StrategyConfig("macd_ema", {"fast_window": 26}))
        self.assertEqual(caught.exception.fields, ("fast_window", "slow_window"))
