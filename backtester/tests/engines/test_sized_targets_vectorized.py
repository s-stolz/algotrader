"""Preservation cases for sized target execution and its independent runtime."""

import unittest
from unittest.mock import patch

import numpy as np
from domain.enums import GapPolicy
from domain.risk import (
    InstrumentSpec,
    ProtectionSetting,
    RoundTurnCommission,
    SizingMode,
    SizingPolicy,
)
from domain.schedule import DailyTradingSchedule
from domain.types import StrategyConfig
from engines.sized_targets_event_driven import run_sized_targets as run_events
from engines.sized_targets_vectorized import run_sized_targets
from run_domain.types import BacktestRequest, ExecutionConfig
from run_execution.orders import execute_minute
from run_execution.target_arrays import TargetExecutionArrays
from strategies.examples.sma_crossover import build_sma_crossover_strategy
from tests.engines.test_parity import _build_price_action_strategy


def run_arrays(request, strategy, decisions):
    rows = list(decisions)
    return run_sized_targets(
        request,
        strategy,
        TargetExecutionArrays(
            np.asarray([row[0] for row in rows], dtype=np.int64),
            np.asarray([row[1:5] for row in rows], dtype=np.float64).reshape(-1, 4),
            np.asarray([row[5] for row in rows], dtype=np.int64),
            np.asarray([row[6] for row in rows], dtype=np.int64),
            np.asarray([row[7] for row in rows], dtype=np.float64),
        ),
    )


class SizedTargetArrayTests(unittest.TestCase):
    def request(self, **execution):
        return BacktestRequest(
            symbols=["X"],
            timeframe="M1",
            start_ms=0,
            end_ms=600000,
            initial_capital=1000,
            strategy=StrategyConfig("sma_crossover", {}, 2),
            instrument=InstrumentSpec(1, "USD", 2, 0.1, 0.1, 0.01),
            execution=ExecutionConfig(**execution),
        )

    def compare(self, request, prices, signals, targets):
        decisions = [
            (i * 60000, *bar, signal, (i + 1) * 60000, target)
            for i, (bar, signal, target) in enumerate(zip(prices, signals, targets))
        ]
        strategy = _build_price_action_strategy(stop_loss_pct=5, take_profit_pct=10)
        vector = run_arrays(request, strategy, iter(decisions))
        event = run_events(request, strategy, (row + (None,) for row in decisions))
        self.assertEqual(vector.fills, event.fills)
        self.assertEqual(vector.trades, event.trades)
        self.assertEqual(len(vector.equity_curve), len(event.equity_curve))
        for left, right in zip(vector.equity_curve, event.equity_curve):
            self.assertEqual(left.timestamp_ms, right.timestamp_ms)
            self.assertEqual(left.positions, right.positions)
            self.assertAlmostEqual(left.cash, right.cash)
            self.assertAlmostEqual(left.equity, right.equity)
        for key in ("order_events", "termination_reason", "intrabar_ambiguous_bar_count"):
            self.assertEqual(vector.diagnostics[key], event.diagnostics[key])
        return vector

    def test_market_target_records_sizing_reference_and_attempts_next_available_open(self):
        request = self.request(
            sizing=SizingPolicy("risk", 10, 10),
            stop_loss=ProtectionSetting("distance", 5),
        )
        strategy = build_sma_crossover_strategy()
        for opening, outcome in ((98, "filled"), (110, "invalid_stop")):
            decisions = [
                (0, 100, 100, 100, 100, -1, 60000, -1),
                (120000, opening, opening, opening, opening, 0, 180000, -1),
            ]
            for run in (run_arrays, run_events):
                with self.subTest(opening=opening, engine=run.__module__):
                    result = run(request, strategy, (row + (None,) for row in decisions))
                    sizing, submitted, terminal = result.diagnostics["order_events"]
                    self.assertEqual(sizing["entry_price"], 100)
                    self.assertNotIn("limit_price", sizing)
                    self.assertNotIn("order_type", sizing)
                    self.assertEqual(submitted["order_type"], "market")
                    self.assertNotIn("limit_price", submitted)
                    self.assertEqual(terminal["outcome"], outcome)
                    self.assertEqual(terminal["timestamp_ms"], 120000)
                    if outcome == "filled":
                        self.assertEqual(terminal["fill_price"], opening)
                    else:
                        self.assertFalse(result.fills)
                        self.assertNotIn("fill_price", terminal)

    def test_round_turn_commission_and_spread_at_protective_exit(self):
        result = self.compare(
            self.request(
                sizing=SizingPolicy("units", 4, 10),
                stop_loss=ProtectionSetting("distance", 3),
                take_profit=ProtectionSetting("none"),
                spread=2,
                candle_quote="mid",
                round_turn_commission=RoundTurnCommission(rate=3.5, units_per_lot=2),
            ),
            [(100, 100, 100, 100)] * 2 + [(100, 100, 97.5, 100)],
            [1, 0, 0],
            [1, 1, 1],
        )
        self.assertEqual([fill.price for fill in result.fills], [101, 97])
        self.assertEqual([fill.fees for fill in result.fills], [3.5, 3.5])

    def test_sizing_modes_preserve_reversal_reduction_and_costs(self):
        prices = [(p, p + 1, p - 1, p) for p in (100, 101, 102, 103, 102, 101, 100, 99)]
        modes: tuple[tuple[SizingMode, float | None], ...] = (
            ("strategy", None),
            ("units", 2),
            ("exposure", 400),
            ("equity_exposure", 40),
            ("risk", 20),
            ("equity_risk", 2),
        )
        for mode, value in modes:
            with self.subTest(mode=mode):
                self.compare(
                    self.request(
                        sizing=SizingPolicy(mode, value, 10),
                        stop_loss=ProtectionSetting("distance", 10),
                        commission_bps=2,
                        slippage_bps=3,
                    ),
                    prices,
                    [1, 0, 1, 1, -1, 0, 2, 0],
                    [2, 2, 4, 1, -2, -2, 0, 0],
                )

    def test_shared_protection_gaps_schedule_and_ambiguous_paths(self):
        prices = [(100, 101, 99, 100)] * 8
        prices[3] = (100, 120, 80, 100)
        for policy in ("conservative", "take_profit_first"):
            from domain.enums import IntrabarExitPolicy

            self.compare(
                self.request(
                    sizing=SizingPolicy("units", 2, 10),
                    stop_loss=ProtectionSetting("distance", 5),
                    take_profit=ProtectionSetting("distance", 10),
                    intrabar_exit_policy=IntrabarExitPolicy(policy),
                ),
                prices,
                [1, 0, 0, 0, -1, 0, 0, 0],
                [2, 2, 2, 2, -2, -2, -2, -2],
            )
        prices = [(100, 100, 100, 100)] * 8
        prices[1] = (0, 100, 0, 100)
        for gap in (GapPolicy.SKIP, GapPolicy.EXPIRE):
            self.compare(
                self.request(
                    sizing=SizingPolicy("units", 2, 10),
                    gap_policy=gap,
                    daily_schedule=DailyTradingSchedule(0, 4, 5),
                ),
                prices,
                [1, 0, 1, 0, 0, 0, 0, 0],
                [2] * 8,
            )

    def test_depletion_and_rejected_entries(self):
        prices = [(100, 100, 100, 100)] * 6
        prices[4] = (20, 30, 10, 25)
        result = self.compare(
            self.request(sizing=SizingPolicy("units", 10, 10), stop_loss=ProtectionSetting("none")),
            prices,
            [1, 0, 0, 0, 0, 0],
            [10] * 6,
        )
        self.assertEqual(result.diagnostics["termination_reason"], "account_depleted")
        self.assertEqual(len(result.equity_curve), 5)
        self.compare(
            self.request(sizing=SizingPolicy("units", 10, 1)), prices, [1, 0, 0, 0, 0, 0], [10] * 6
        )

    def test_empty_execution_rejected(self):
        strategy = build_sma_crossover_strategy()
        for run in (run_arrays, run_events):
            with self.assertRaisesRegex(ValueError, "No executable bars"):
                run(self.request(sizing=SizingPolicy()), strategy, iter([]))

    def test_quiet_bars_use_array_accounting_without_per_bar_dispatch(self):
        count = 10000
        with patch(
            "engines.sized_targets_vectorized.execute_minute", wraps=execute_minute
        ) as execute:
            result = self.compare(
                self.request(sizing=SizingPolicy("units", 2, 10)),
                [(100, 101, 99, 100)] * count,
                [1] + [0] * (count - 1),
                [2] * count,
            )
        self.assertEqual(len(result.equity_curve), count)
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(result.equity_curve[-1].positions, {"X": 2})

    def test_sparse_price_paths_match_independent_runtime(self):
        for seed in range(20):
            with self.subTest(seed=seed):
                random = np.random.default_rng(seed)
                closes = 100 + np.cumsum(random.uniform(-3, 3, 80))
                prices = [(price, price + 2, price - 2, price) for price in closes]
                signals = [int(random.choice([-1, 1, 2])) if i % 11 == 0 else 0 for i in range(80)]
                targets = [0 if signal == 2 else signal * 2 for signal in signals]
                self.compare(
                    self.request(
                        sizing=SizingPolicy("equity_risk", 2, 10),
                        stop_loss=ProtectionSetting("distance", 6),
                        take_profit=ProtectionSetting("distance", 9),
                        commission_bps=1,
                        slippage_bps=2,
                    ),
                    prices,
                    signals,
                    targets,
                )
