"""Source data behavior, independent of any custom trading strategy."""

import unittest
from dataclasses import replace

import numpy as np
import pandas as pd
from app.backtest_runner import run_backtest, run_backtest_with_market_data
from data.market_data import load_market_data_bundle
from domain.enums import AllowedDirections, BacktestEngine
from domain.types import ProtectiveExitSpec, StrategyConfig
from indicator_engine.indicators.currency_strength import CurrencyStrength
from run_domain.types import BacktestRequest, ExecutionConfig
from strategies.base import BarStrategyModel, IndicatorFeatureRequirement, StrategyDefinition
from strategies.conditions import ConditionRule

DAY = 86_400_000
STEP = 300_000
START = 20000 * DAY
ASSETS = CurrencyStrength.spec.required_assets or []


def candles(symbol, times, close):
    return pd.DataFrame(
        dict(
            timestamp_ms=times, symbol=symbol, open=1.0, high=2.1, low=1.0, close=close, volume=1.0
        )
    )


def fixture(count=8):
    times = START + np.arange(-1, count) * STEP
    sources = {
        asset: candles(asset, times, 1.0 + np.arange(len(times)) * (i + 1) / 1000)
        for i, asset in enumerate(ASSETS)
    }
    return candles("TEST", times, 2.0), sources


def strategy(protection=None):
    model = BarStrategyModel(
        entry_conditions=(ConditionRule.above("close", "open"),),
        exit_conditions=(ConditionRule.below("close", "open"),),
        target_quantity=1,
        protective_exit=protection or ProtectiveExitSpec(),
    )
    return StrategyDefinition(
        strategy_id="source_fixture",
        feature_specs=("strength",),
        indicator_requirements=(
            IndicatorFeatureRequirement(
                feature_name="strength",
                indicator_id="currency_strength",
                output_key="EUR",
                output_asset="FX",
            ),
        ),
        decision_model=model.build_signals,
        position_builder=model.build_positions,
        bar_model=model,
    )


def request(engine=BacktestEngine.VECTORIZED, end=START + 8 * STEP):
    return BacktestRequest(
        symbols=["TEST"],
        timeframe="M5",
        start_ms=START,
        end_ms=end,
        initial_capital=10000,
        strategy=StrategyConfig(strategy_id="source_fixture"),
        engine=engine,
        execution=ExecutionConfig(allowed_directions=AllowedDirections.LONG_ONLY),
    )


class SourceFeatureTests(unittest.TestCase):
    def test_crossovers_begin_with_in_window_snapshots_in_both_engines(self):
        bars, sources = fixture()
        bars.loc[bars.timestamp_ms.isin([START - STEP, START + STEP]), "close"] = 0.5
        original = strategy()
        model = replace(
            original.require_v1_parity_model(),
            entry_conditions=(ConditionRule.crossover("close", "open"),),
        )
        original = replace(original, bar_model=model)
        results = [
            run_backtest(
                request=request(engine), bars=bars, strategy=original, feature_bars=sources
            )
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual([fill.timestamp_ms for fill in results[0].fills], [START + 3 * STEP])

    def test_short_entries_are_blocked_but_short_cover_remains_available(self):
        bars, sources = fixture()
        bars["close"] = 0.5
        bars.loc[bars.timestamp_ms == START + 3 * STEP, "close"] = 2.0
        sources[ASSETS[0]] = sources[ASSETS[0]].loc[lambda f: f.timestamp_ms != START + 2 * STEP]
        results = [
            run_backtest(
                request=replace(
                    request(engine),
                    execution=ExecutionConfig(allowed_directions=AllowedDirections.SHORT_ONLY),
                ),
                bars=bars,
                strategy=strategy(),
                feature_bars=sources,
            )
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual(
            [fill.timestamp_ms for fill in results[0].fills], [START + STEP, START + 4 * STEP]
        )

    def test_missing_mapping_is_error_but_empty_source_skips_without_dropping_bars(self):
        bars, sources = fixture()
        sources.pop(ASSETS[0])
        with self.assertRaisesRegex(ValueError, "Missing required indicator sources"):
            run_backtest(request=request(), bars=bars, strategy=strategy(), feature_bars=sources)
        sources[ASSETS[0]] = pd.DataFrame()
        for engine in BacktestEngine:
            result = run_backtest(
                request=request(engine), bars=bars, strategy=strategy(), feature_bars=sources
            )
            self.assertEqual(result.fills, [])
            self.assertEqual(len(result.equity_curve), 8)

    def test_both_engines_preserve_signal_exit_during_source_gap(self):
        bars, sources = fixture()
        bars.loc[bars.timestamp_ms == START + 3 * STEP, "close"] = 0.5
        sources[ASSETS[0]] = sources[ASSETS[0]].loc[lambda f: f.timestamp_ms != START + 2 * STEP]
        results = [
            run_backtest(
                request=request(engine), bars=bars, strategy=strategy(), feature_bars=sources
            )
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual(results[0].equity_curve, results[1].equity_curve)
        self.assertEqual(
            [f.timestamp_ms for f in results[0].fills], [START + STEP, START + 4 * STEP]
        )

    def test_both_engines_keep_protective_exit_and_suppress_reentry(self):
        bars, sources = fixture()
        bars.loc[bars.timestamp_ms == START + 3 * STEP, "low"] = 0.5
        sources[ASSETS[0]] = sources[ASSETS[0]].loc[lambda f: f.timestamp_ms != START + 2 * STEP]
        model = strategy(ProtectiveExitSpec(stop_loss_pct=10))
        results = [
            run_backtest(request=request(engine), bars=bars, strategy=model, feature_bars=sources)
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual(len(results[0].fills), 2)
        self.assertEqual(results[0].fills[-1].timestamp_ms, START + 3 * STEP)


class SourceLoaderTests(unittest.TestCase):
    def test_deduplicated_loading_matches_supplied_data_for_each_engine(self):
        bars, sources = fixture()
        sources["TEST"] = bars

        class Adapter:
            def __init__(self):
                self.calls = []

            def fetch_bars(self, *, symbol, timeframe, start_ms, end_ms, exchange=None, limit=None):
                self.calls.append((symbol, start_ms, end_ms, limit, exchange))
                frame = sources[symbol]
                if start_ms is not None:
                    frame = frame.loc[frame.timestamp_ms >= start_ms]
                frame = frame.loc[frame.timestamp_ms < end_ms]
                return frame.tail(limit) if limit is not None else frame.copy()

        model = strategy()
        model = replace(model, indicator_requirements=model.indicator_requirements * 2)
        for engine in BacktestEngine:
            adapter = Adapter()
            loaded = run_backtest_with_market_data(
                request=request(engine), strategy=model, data_adapter=adapter
            )
            supplied = run_backtest(
                request=request(engine), bars=bars, strategy=model, feature_bars=sources
            )
            self.assertEqual(loaded.fills, supplied.fills)
            self.assertEqual(loaded.equity_curve, supplied.equity_curve)
            self.assertEqual(len(adapter.calls), len(sources) * 2)
            self.assertEqual(set(c[0] for c in adapter.calls), set(sources))

    def test_traded_source_is_fetched_only_once_per_interval(self):
        bars, sources = fixture()
        calls = []

        class Adapter:
            def fetch_bars(self, **kwargs):
                calls.append(kwargs)
                return sources[kwargs["symbol"]]

        bundle = load_market_data_bundle(
            request=replace(request(), symbols=[ASSETS[0]]),
            strategy=strategy(),
            data_adapter=Adapter(),
        )
        self.assertEqual(len(calls), len(ASSETS) * 2)
        self.assertEqual(bundle.traded_bars.symbol.unique().tolist(), [ASSETS[0]])


class DailyFeatureCaptureTests(unittest.TestCase):
    def model(self, minute=15):
        model = strategy()
        return replace(
            model,
            feature_specs=("captured",),
            indicator_requirements=(
                IndicatorFeatureRequirement(
                    "captured", "sma", None, {"window": 1}, capture_at_utc_minute=minute
                ),
            ),
        )

    def test_both_engines_wait_for_capture_then_fill_at_next_open(self):
        bars = candles("TEST", START + np.arange(8) * STEP, 2.0)
        results = [
            run_backtest(request=request(engine), bars=bars, strategy=self.model())
            for engine in BacktestEngine
        ]
        self.assertEqual(results[0].fills, results[1].fills)
        self.assertEqual(results[0].equity_curve, results[1].equity_curve)
        self.assertEqual([fill.timestamp_ms for fill in results[0].fills], [START + 3 * STEP])

    def test_midday_loader_includes_capture_history(self):
        bars = candles("TEST", START + np.arange(-2, 8) * STEP, 2.0)
        calls = []

        class Adapter:
            def fetch_bars(self, *, start_ms, end_ms, **kwargs):
                calls.append(start_ms)
                return bars.loc[(bars.timestamp_ms >= start_ms) & (bars.timestamp_ms < end_ms)]

        for engine in BacktestEngine:
            result = run_backtest_with_market_data(
                request=replace(request(engine), start_ms=START + 5 * STEP),
                strategy=self.model(),
                data_adapter=Adapter(),
            )
            self.assertEqual(result.fills[0].timestamp_ms, START + 6 * STEP)
        self.assertTrue(all(start < START for start in calls))


class SymbolOutputSelectionTests(unittest.TestCase):
    def test_symbol_mapping_selects_same_aggregate_output_in_both_engines(self):
        bars, sources = fixture()
        original = strategy()
        requirement = original.indicator_requirements[0]
        mapped = replace(
            original,
            indicator_requirements=(
                replace(requirement, output_key=None, output_key_by_symbol={"TEST": "EUR"}),
            ),
        )
        for engine in BacktestEngine:
            expected = run_backtest(
                request=request(engine), bars=bars, strategy=original, feature_bars=sources
            )
            actual = run_backtest(
                request=request(engine), bars=bars, strategy=mapped, feature_bars=sources
            )
            self.assertEqual(actual.fills, expected.fills)
            self.assertEqual(actual.equity_curve, expected.equity_curve)

    def test_unsupported_symbol_fails_in_each_engine(self):
        bars, sources = fixture()
        original = strategy()
        mapped = replace(
            original,
            indicator_requirements=(
                replace(
                    original.indicator_requirements[0],
                    output_key=None,
                    output_key_by_symbol={"OTHER": "EUR"},
                ),
            ),
        )
        for engine in BacktestEngine:
            with (
                self.subTest(engine=engine),
                self.assertRaisesRegex(ValueError, "no output configured"),
            ):
                run_backtest(
                    request=request(engine), bars=bars, strategy=mapped, feature_bars=sources
                )
