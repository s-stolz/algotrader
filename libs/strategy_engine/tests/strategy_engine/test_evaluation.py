"""Compare installed array and completed-candle consumers in a clean interpreter."""

import subprocess
import sys
import unittest
from pathlib import Path


class InstalledEvaluationTests(unittest.TestCase):
    def test_consumers_share_accepted_sma_decisions(self):
        subprocess.run([sys.executable, "-I", str(Path(__file__)), "sma"], check=True)

    def test_completed_targets_obey_direction_after_sizing(self):
        from domain import AllowedDirections, ExecutionArrayBundle, StrategyConfig
        from strategies.registry import resolve_strategy
        from strategy_engine.evaluation import evaluate_completed_bars

        def reverse(bundle):
            quantities = bundle.target_quantity_by_symbol["BTCUSD"]
            return ExecutionArrayBundle(bundle.timestamp_ms, {"BTCUSD": [-q for q in quantities]})

        for direction in (AllowedDirections.LONG_ONLY, AllowedDirections.SHORT_ONLY):
            strategy = resolve_strategy(StrategyConfig("sma_crossover", {}, 2))
            strategy.sizing_model = reverse
            with (
                self.subTest(direction=direction),
                self.assertRaisesRegex(ValueError, direction.value),
            ):
                list(evaluate_completed_bars(strategy, sma_bars(), "M5", direction))

    def test_consumers_share_opening_range_commands(self):
        subprocess.run([sys.executable, "-I", str(Path(__file__)), "orders"], check=True)


def check_orders():
    import pandas as pd
    from domain.types import StrategyConfig
    from strategies.registry import resolve_strategy
    from strategy_engine.evaluation import OrderDecision, evaluate_completed_bars
    from strategy_engine.indicators import build_feature_frame
    from strategy_engine.order_bars import close_timestamps, feature_matrix

    config = StrategyConfig(
        "opening_range_breakout",
        {
            "start_time": "08:00",
            "end_time": "08:30",
            "close_time": "15:00",
        },
        2,
    )
    bars = pd.DataFrame(
        dict(
            timestamp_ms=[minute * 60_000 for minute in range(480, 515, 5)],
            symbol="BTCUSD",
            open=100,
            high=[101, 102, 101, 103, 101, 100, 110],
            low=99,
            close=100,
            volume=1.0,
        )
    )
    batch = resolve_strategy(config)
    assert batch.order_model is not None
    featured = build_feature_frame(bars=bars, strategy=batch, timeframe="M5")
    commands = batch.order_model.build_commands(
        feature_matrix(featured, "BTCUSD"), close_timestamps(bars, "M5")
    )
    assert [command.effective_at_ms for command in commands] == [510 * 60_000] * 2
    decisions = evaluate_completed_bars(resolve_strategy(config), bars, "M5")
    observed = []
    for decision in decisions:
        assert isinstance(decision, OrderDecision)
        observed.extend(decision.commands)
    assert observed == list(commands)


def sma_bars():
    import pandas as pd

    prices = [*range(121, 100, -1), *range(102, 116), *range(114, 98, -1)]
    return pd.DataFrame(
        dict(
            timestamp_ms=[i * 300_000 for i in range(len(prices))],
            symbol="BTCUSD",
            open=prices,
            high=prices,
            low=prices,
            close=prices,
            volume=1.0,
        )
    )


def check_sma():
    from domain.enums import AllowedDirections, StrategySignal
    from domain.types import StrategyConfig
    from strategies.registry import resolve_revision, resolve_strategy
    from strategy_engine.evaluation import TargetDecision, evaluate_completed_bars
    from strategy_engine.indicators import build_feature_frame
    from strategy_engine.order_bars import feature_matrix

    source = b"""
from domain import PositionSide
from execution import fixed_quantity_sizer, long_only_rule
from execution.risk import long_only_rule as risk
from execution.sizing import fixed_quantity_sizer as size
from strategies.registry import register_strategy
from strategies.examples.sma_crossover import build_sma_crossover_strategy
from strategies import StrategyDefinition

@register_strategy("private_sma")
def build(fast_window: int = 5, slow_window: int = 20) -> StrategyDefinition:
    strategy = build_sma_crossover_strategy(fast_window=fast_window, slow_window=slow_window)
    strategy.strategy_id = "private_sma"
    assert size is fixed_quantity_sizer and risk is long_only_rule
    assert PositionSide.LONG.value == "long"
    strategy.sizing_model = size(1)
    strategy.risk_rules = (risk,)
    return strategy
"""
    revision = ("private_sma", 7, "local.py", source)
    bars = sma_bars()
    for identity, version in (("sma_crossover", 2), ("private_sma", 7)):
        for parameters, buy, sell in (
            ({}, 28, 42),
            ({"fast_window": 8, "slow_window": 21}, 29, 43),
        ):
            config = StrategyConfig(identity, parameters, version)

            def load():
                return (
                    resolve_revision(config, revision) if version == 7 else resolve_strategy(config)
                )

            batch = load()
            features = feature_matrix(build_feature_frame(bars=bars, strategy=batch), "BTCUSD")
            signals = batch.decision_model(features).signals_by_symbol["BTCUSD"]
            assert [(i, s) for i, s in enumerate(signals) if s] == [(buy, 1), (sell, -1)]
            decisions = list(
                evaluate_completed_bars(load(), bars, "M5", AllowedDirections.LONG_ONLY)
            )
            assert decisions[0].boundary_ms == parameters.get("slow_window", 20) * 300_000
            for decision in decisions:
                assert isinstance(decision, TargetDecision)
                index = decision.boundary_ms // 300_000 - 1
                assert decision.signal == signals[index]
                if index == buy:
                    assert decision.target_quantity == 1
                elif index == sell:
                    assert decision.target_quantity == 0
                else:
                    assert decision.signal == StrategySignal.HOLD
                    assert decision.target_quantity is None


if __name__ == "__main__":
    forbidden = {
        "adapters",
        "app",
        "backtester",
        "broker_service",
        "ctrader_open_api",
        "data",
        "db_accessor_client",
        "engines",
        "fastapi",
        "http.client",
        "httpx",
        "psycopg",
        "redis",
        "requests",
        "run_domain",
        "run_execution",
        "sqlalchemy",
        "sqlite3",
        "trading_service",
        "urllib.request",
    }

    def check_import(event, args):
        if event == "import" and (args[0] in forbidden or args[0].split(".")[0] in forbidden):
            raise AssertionError(f"Strategy evaluation imported {args[0]}")

    sys.addaudithook(check_import)
    {"sma": check_sma, "orders": check_orders}[sys.argv[1]]()
    assert not forbidden.intersection(sys.modules)
