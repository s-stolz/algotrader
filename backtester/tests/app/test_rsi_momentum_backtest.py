"""Registered strategy runs with computed indicators and saved chart metadata."""

import unittest
from dataclasses import replace

import numpy as np
import pandas as pd
from app.backtest_runner import run_backtest, run_backtest_with_market_data
from domain.enums import BacktestEngine
from domain.risk import InstrumentSpec, ProtectionSetting, SizingPolicy
from domain.types import StrategyConfig
from run_domain.types import BacktestRequest, ExecutionConfig


class RsiMomentumBacktestTests(unittest.TestCase):
    def test_registered_strategy_computes_features_and_saves_both_indicators(self):
        prices = 100 + 10 * np.sin(np.arange(100) / 3)
        bars = pd.DataFrame(
            {
                "timestamp_ms": np.arange(100) * 60000,
                "symbol": "TEST",
                "open": prices,
                "high": prices + 2,
                "low": prices - 2,
                "close": prices,
                "volume": 1.0,
            }
        )
        request = BacktestRequest(
            symbols=["TEST"],
            timeframe="M1",
            start_ms=0,
            end_ms=6000000,
            initial_capital=10000,
            market_min_move=0.01,
            strategy=StrategyConfig("rsi_momentum", {"rsi_period": 2, "atr_period": 3}, 1),
            instrument=InstrumentSpec(1, "USD", 1, 1, 1, 0.01),
            execution=ExecutionConfig(sizing=SizingPolicy("units", 1, 1)),
        )
        vector = run_backtest(request=request, bars=bars)
        event = run_backtest(
            request=replace(request, engine=BacktestEngine.EVENT_DRIVEN), bars=bars
        )
        self.assertTrue(vector.fills)
        self.assertEqual(vector.fills, event.fills)
        self.assertEqual(vector.trades, event.trades)
        self.assertEqual(vector.diagnostics["order_events"], event.diagnostics["order_events"])
        self.assertEqual(
            vector.diagnostics["chart_indicators"], event.diagnostics["chart_indicators"]
        )
        indicators = vector.diagnostics["chart_indicators"]["items"]
        self.assertEqual(len(indicators), 2)
        self.assertEqual({item["indicator_id"] for item in indicators}, {"rsi", "atr"})

    def test_fill_relative_prices_and_independent_overrides(self):
        # The third close crosses 70 with ATR 1.50. The following open gaps to
        # 102; a fresh opposite crossing while positioned must be ignored.
        prices = np.array(
            [
                [100, 101, 99, 100],
                [100, 100, 99, 99.5],
                [99.5, 100.5, 99, 100],
                [102, 102, 101, 101.5],
                [101.5, 101.5, 100.5, 101],
                [101, 109, 101, 108],
            ]
        )
        for short in (False, True):
            rows = prices if not short else 200 - prices[:, [0, 2, 1, 3]]
            bars = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
            bars = bars.assign(timestamp_ms=np.arange(len(rows)) * 60000, symbol="TEST", volume=1)
            fill = 98 if short else 102
            sign = -1 if short else 1
            for stop, target, stop_distance, target_distance in (
                (None, None, 3, 6),
                (ProtectionSetting("distance", 1.25), None, 1.25, 6),
                (None, ProtectionSetting("percent", 5), 3, fill * 0.05),
            ):
                for engine in BacktestEngine:
                    with self.subTest(short=short, stop=stop, target=target, engine=engine):
                        request = BacktestRequest(
                            symbols=["TEST"],
                            timeframe="M1",
                            start_ms=0,
                            end_ms=360000,
                            initial_capital=10000,
                            engine=engine,
                            strategy=StrategyConfig(
                                "rsi_momentum", {"rsi_period": 1, "atr_period": 1}, 1
                            ),
                            instrument=InstrumentSpec(1, "USD", 1, 1, 1, 0.01),
                            execution=ExecutionConfig(
                                sizing=SizingPolicy("risk", 9, 1),
                                stop_loss=stop,
                                take_profit=target,
                            ),
                        )
                        result = run_backtest(request=request, bars=bars)
                        first = result.fills[0]
                        self.assertEqual((first.timestamp_ms, first.price), (180000, fill))
                        assert first.stop_loss_price is not None
                        assert first.take_profit_price is not None
                        self.assertAlmostEqual(first.stop_loss_price, fill - sign * stop_distance)
                        self.assertAlmostEqual(
                            first.take_profit_price, fill + sign * target_distance
                        )
                        if stop is None:
                            self.assertEqual(len(result.fills), 2)
                            self.assertEqual(result.fills[1].timestamp_ms, 300000)
                        if stop is None and target is None:
                            gap = bars.copy()
                            gap.loc[3:, ["open", "high", "low", "close"]] -= sign * 7
                            entry = run_backtest(request=request, bars=gap).fills[0]
                            self.assertEqual(entry.price, fill - sign * 7)
                            self.assertEqual(entry.stop_loss_price, entry.price - sign * 3)

    def test_invalid_fill_level_rejects_entry_and_later_crossing_can_trade(self):
        for short in (False, True):
            prices = np.array(
                [
                    [100, 101, 99, 100],
                    [100, 100, 99, 99.5],
                    [99.5, 100.5, 99, 100],
                ]
            )
            if short:
                prices = 200 - prices[:, [0, 2, 1, 3]]
            prices = np.vstack([prices, [[2, 2, 2, 2], [2, 3, 2, 3], [10, 10, 10, 10]]])
            bars = pd.DataFrame(prices, columns=["open", "high", "low", "close"])
            bars = bars.assign(timestamp_ms=np.arange(len(bars)) * 60000, symbol="TEST", volume=1)
            for engine in BacktestEngine:
                for sizing in (SizingPolicy("units", 1, 1), SizingPolicy("risk", 9, 1)):
                    with self.subTest(engine=engine, short=short, sizing=sizing):
                        request = BacktestRequest(
                            symbols=["TEST"],
                            timeframe="M1",
                            start_ms=0,
                            end_ms=360000,
                            initial_capital=10000,
                            engine=engine,
                            strategy=StrategyConfig(
                                "rsi_momentum", {"rsi_period": 1, "atr_period": 1}, 1
                            ),
                            instrument=InstrumentSpec(1, "USD", 1, 0.01, 0.01, 0.01),
                            execution=ExecutionConfig(sizing=sizing),
                        )
                        result = run_backtest(request=request, bars=bars)
                        rejections = [
                            e["outcome"]
                            for e in result.diagnostics["order_events"]
                            if e["timestamp_ms"] == 180000
                        ]
                        self.assertIn("invalid_target" if short else "invalid_stop", rejections)
                        self.assertEqual([f.timestamp_ms for f in result.fills], [300000])

    def test_first_in_window_cross_uses_warmup_without_trading_in_warmup(self):
        bars = pd.DataFrame(
            [
                [100, 101, 99, 100],
                [100, 100, 99, 99.5],
                [99.5, 100.5, 99, 100],
                [102, 102, 101, 101.5],
            ],
            columns=["open", "high", "low", "close"],
        ).assign(timestamp_ms=[0, 60000, 120000, 180000], symbol="TEST", volume=1)

        class Adapter:
            def fetch_bars(self, *, start_ms, end_ms, limit=None, **kwargs):
                frame = bars.loc[bars.timestamp_ms < end_ms]
                if start_ms is not None:
                    frame = frame.loc[frame.timestamp_ms >= start_ms]
                return frame.tail(limit) if limit is not None else frame

        for engine in BacktestEngine:
            with self.subTest(engine=engine):
                request = BacktestRequest(
                    symbols=["TEST"],
                    timeframe="M1",
                    start_ms=120000,
                    end_ms=240000,
                    initial_capital=10000,
                    engine=engine,
                    strategy=StrategyConfig("rsi_momentum", {"rsi_period": 1, "atr_period": 1}, 1),
                    instrument=InstrumentSpec(1, "USD", 1, 1, 1, 0.01),
                    execution=ExecutionConfig(sizing=SizingPolicy("units", 1, 1)),
                )
                result = run_backtest(request=request, bars=bars)
                self.assertEqual([(f.timestamp_ms, f.price) for f in result.fills], [(180000, 102)])
                self.assertEqual([p.timestamp_ms for p in result.equity_curve], [120000, 180000])
                market_result = run_backtest_with_market_data(
                    request=request, data_adapter=Adapter()
                )
                self.assertEqual(market_result.fills, result.fills)
                self.assertEqual(market_result.equity_curve, result.equity_curve)

    def test_direct_runs_reject_unsupported_strategy_sizing(self):
        from strategies.examples.rsi_momentum import build_rsi_momentum

        for engine in BacktestEngine:
            request = BacktestRequest(
                symbols=["TEST"],
                timeframe="M1",
                start_ms=0,
                end_ms=360000,
                initial_capital=10000,
                engine=engine,
                strategy=StrategyConfig("rsi_momentum", {}, 1),
                instrument=InstrumentSpec(1, "USD", 1, 1, 1, 0.01),
                execution=ExecutionConfig(sizing=SizingPolicy("strategy")),
            )
            for strategy in (None, build_rsi_momentum()):
                with self.subTest(engine=engine, explicit=strategy is not None):
                    with self.assertRaisesRegex(ValueError, "does not provide a position size"):
                        run_backtest(request=request, bars=pd.DataFrame(), strategy=strategy)
                    with self.assertRaisesRegex(ValueError, "does not provide a position size"):
                        run_backtest_with_market_data(request=request, strategy=strategy)
