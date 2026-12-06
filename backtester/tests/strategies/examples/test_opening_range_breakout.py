import unittest
from dataclasses import replace
from datetime import datetime, timezone
from typing import Literal

import pandas as pd
from app.backtest_runner import run_backtest
from domain.enums import BacktestEngine, ExitReason, OrderSide
from domain.orders import IntrabarExecutionPolicy
from domain.risk import InstrumentSpec, ProtectionSetting, SizingPolicy
from domain.types import BacktestRequest, ExecutionConfig, StrategyConfig
from strategies.examples.opening_range_breakout import build_opening_range_breakout
from strategies.registry import InvalidParameterCombinationError


def utc_ms(day, clock):
    timestamp = datetime.fromisoformat(f"2025-03-{day}T{clock}").replace(tzinfo=timezone.utc)
    return int(timestamp.timestamp() * 1000)


def candle(
    timestamp: int, opening: float = 99, high: float = 100, low: float = 98, close: float = 99
):
    return dict(timestamp_ms=timestamp, open=opening, high=high, low=low, close=close, volume=10)


def formation(day):
    return [candle(utc_ms(day, f"09:{minute}")) for minute in range(30, 60, 5)]


class OpeningRangeBreakoutTests(unittest.TestCase):
    def test_cutoff_requires_canonical_clock_minutes(self):
        for value in ("24:00", "9:30", "T0930", "16:00:00", "16:00Z", "１６:００"):
            with self.subTest(value=value):
                with self.assertRaises(InvalidParameterCombinationError) as error:
                    build_opening_range_breakout(close_time=value)
                self.assertEqual(error.exception.fields, ("close_time",))
                self.assertEqual(str(error.exception), "Enter a UTC time in HH:MM format")

    def run_engines(
        self,
        strategy_bars,
        minutes,
        *,
        parameters=None,
        start_ms=None,
        candle_quote: Literal["bid", "ask", "mid"] = "bid",
        **execution,
    ):
        request = BacktestRequest(
            symbols=["X"],
            timeframe="M5",
            start_ms=start_ms or strategy_bars[0]["timestamp_ms"],
            end_ms=minutes[-1]["timestamp_ms"] + 60000,
            strategy=StrategyConfig("opening_range_breakout", parameters or {}, 2),
            execution=ExecutionConfig(
                execution_mode="orders",
                candle_quote=candle_quote,
                sizing=SizingPolicy("units", 50, 1),
                **execution,
            ),
            instrument=InstrumentSpec(1, "USD", 1, 1, 1, 0.01),
            market_min_move=0.01,
            initial_capital=6000,
        )
        results = [
            run_backtest(
                request=replace(request, engine=engine),
                bars=pd.DataFrame(strategy_bars),
                execution_bars=pd.DataFrame(minutes),
            )
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual(results[0].trades, results[1].trades)
        self.assertEqual(
            results[0].diagnostics["order_events"], results[1].diagnostics["order_events"]
        )
        return results[0]

    def test_spread_affects_fill_but_only_candle_prices_trigger_a_breakout(self):
        range_bars = formation("10")
        range_end = int(range_bars[-1]["timestamp_ms"]) + 5 * 60_000
        crossing = range_end + 60_000
        for side, edge, high, low, fill_price in (
            (OrderSide.BUY, 100, 100.05, 99.95, 100.04),
            (OrderSide.SELL, 98, 98.05, 97.95, 97.96),
        ):
            with self.subTest(side=side):
                result = self.run_engines(
                    range_bars,
                    [
                        candle(range_end, edge, edge, edge, edge),
                        candle(crossing, edge, high, low, edge),
                    ],
                    spread=0.03,
                    candle_quote="bid" if side == OrderSide.BUY else "ask",
                )
                (fill,) = result.fills
                self.assertEqual((fill.side, fill.timestamp_ms), (side, crossing))
                self.assertAlmostEqual(fill.price, fill_price)

    def test_strict_break_gap_and_utc_exit_across_dst(self):
        for day in ("07", "10"):
            with self.subTest(day=day):
                result = self.run_engines(
                    formation(day),
                    [
                        candle(utc_ms(day, "10:00")),
                        candle(utc_ms(day, "10:01"), 101, 101, 100, 100),
                        candle(utc_ms(day, "16:02"), 102, 102, 102, 102),
                    ],
                )
                entry, exit_fill = result.fills
                self.assertEqual(
                    (entry.timestamp_ms, entry.price, entry.stop_loss_price),
                    (utc_ms(day, "10:01"), 101, 98),
                )
                self.assertEqual(
                    (exit_fill.timestamp_ms, exit_fill.price, exit_fill.exit_reason),
                    (utc_ms(day, "16:02"), 102, ExitReason.SIGNAL),
                )
                events = result.diagnostics["order_events"]
                self.assertEqual(
                    [e["trigger_price"] for e in events if e["outcome"] == "submit"],
                    [100.01, 97.99],
                )
                self.assertEqual(sum(e["outcome"] == "oco_cancelled" for e in events), 1)

    def test_midnight_cutoff_closes_at_the_start_of_the_next_utc_day(self):
        opening = utc_ms("10", "10:00")
        cutoff = utc_ms("11", "00:00")
        result = self.run_engines(
            formation("10"),
            [candle(opening, 101, 101, 101, 101), candle(cutoff, 102, 102, 102, 102)],
            parameters={"close_time": "00:00"},
        )
        self.assertEqual([fill.timestamp_ms for fill in result.fills], [opening, cutoff])
        self.assertEqual(result.fills[-1].exit_reason, ExitReason.SIGNAL)

    def test_first_post_range_minute_can_break_and_close_back_inside(self):
        result = self.run_engines(
            formation("10"),
            [candle(utc_ms("10", "10:00"), 99, 99.5, 97.99, 99)],
            start_ms=utc_ms("10", "10:00"),
            slippage_bps=10,
        )
        (entry,) = result.fills
        self.assertEqual(entry.side, OrderSide.SELL)
        self.assertAlmostEqual(entry.price, 97.99 * 0.999)
        self.assertEqual(entry.stop_loss_price, 100)

    def test_percentage_exits_follow_fill_and_overnight_trade_skips_next_session(self):
        result = self.run_engines(
            formation("10") + formation("11"),
            [
                candle(utc_ms("10", "10:00"), 102, 102, 102, 102),
                candle(utc_ms("10", "16:00"), 102, 102, 102, 102),
                candle(utc_ms("11", "10:00"), 102, 109, 102, 108),
                candle(utc_ms("11", "10:01"), 99, 101, 96, 98),
            ],
            stop_loss=ProtectionSetting("percent", 2),
            take_profit=ProtectionSetting("percent", 5),
        )
        entry, exit_fill = result.fills
        assert entry.stop_loss_price is not None and entry.take_profit_price is not None
        self.assertAlmostEqual(entry.stop_loss_price, 99.96)
        self.assertAlmostEqual(entry.take_profit_price, 107.10)
        self.assertEqual(exit_fill.exit_reason, ExitReason.TAKE_PROFIT)
        self.assertEqual(exit_fill.timestamp_ms, utc_ms("11", "10:00"))
        self.assertEqual(
            sum(
                e["outcome"] == "position_open_ignored" for e in result.diagnostics["order_events"]
            ),
            2,
        )

    def test_missing_formation_and_expired_entries(self):
        result = self.run_engines(
            formation("10")[:2] + formation("10")[3:] + formation("11"),
            [
                candle(utc_ms("10", "10:00"), 99, 110, 90, 99),
                candle(utc_ms("11", "10:00")),
                candle(utc_ms("11", "10:18"), 99, 110, 90, 99),
            ],
            parameters={"close_time": "10:15"},
        )
        self.assertFalse(result.fills)
        self.assertEqual(
            [
                e["timestamp_ms"]
                for e in result.diagnostics["order_events"]
                if e["outcome"] == "expired"
            ],
            [utc_ms("11", "10:15")] * 2,
        )

    def test_ambiguous_minute_uses_run_policy(self):
        bars = [candle(utc_ms("10", "10:00"), 99, 101, 97, 99)]
        for policy in (IntrabarExecutionPolicy.CONSERVATIVE, IntrabarExecutionPolicy.OPTIMISTIC):
            result = self.run_engines(formation("10"), bars, intrabar_execution_policy=policy)
            self.assertEqual(len(result.trades), 1)
            self.assertEqual(result.trades[0].exit_reason, ExitReason.STOP_LOSS)
            self.assertEqual(result.diagnostics["intrabar_ambiguous_bar_count"], 1)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.run_engines(
                formation("10"), bars, intrabar_execution_policy=IntrabarExecutionPolicy.ERROR
            )
