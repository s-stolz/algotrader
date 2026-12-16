"""Source data behavior, independent of any custom trading strategy."""

import unittest
from dataclasses import replace
from typing import cast

import numpy as np
import pandas as pd
from domain.types import ProtectiveExitSpec
from indicator_engine import BarTensor
from indicator_engine.indicators.currency_strength import CurrencyStrength
from strategies.base import BarStrategyModel, IndicatorFeatureRequirement, StrategyDefinition
from strategies.conditions import ConditionRule
from strategy_engine.indicators import build_feature_frame
from strategy_engine.source_features import SourceFeatureStream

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


class SourceFeatureTests(unittest.TestCase):
    def test_stream_values_match_batch_through_gaps_and_daily_recovery(self):
        bars, sources = fixture(300)
        sources[ASSETS[2]] = sources[ASSETS[2]].loc[lambda f: f.timestamp_ms != START + 2 * STEP]
        expected = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        stream = SourceFeatureStream(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        actual = [stream.update(int(t)) for t in bars.timestamp_ms]
        np.testing.assert_allclose([f["strength"] for f in actual], expected.strength)
        self.assertEqual(
            [f["indicators_available"] for f in actual], expected.indicators_available.tolist()
        )
        self.assertEqual(actual[-1]["indicators_available"], 1.0)

    def test_source_symbol_mismatch_is_rejected(self):
        bars, sources = fixture()
        sources[ASSETS[0]] = sources[ASSETS[1]]
        with self.assertRaisesRegex(ValueError, "different symbol"):
            build_feature_frame(
                bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
            )

    def test_midday_request_uses_full_anchor_history(self):
        bars, sources = fixture(160)
        model = strategy()
        full = build_feature_frame(bars=bars, strategy=model, timeframe="M5", feature_bars=sources)
        later = build_feature_frame(
            bars=bars.loc[bars.timestamp_ms >= START + 12 * 3_600_000],
            strategy=model,
            timeframe="M5",
            feature_bars=sources,
        )
        np.testing.assert_allclose(
            later.strength, full.loc[full.index.isin(later.index), "strength"]
        )

    def test_features_match_full_daily_indicator_and_preserve_trade_timestamps(self):
        bars, sources = fixture()
        featured = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        tensor = BarTensor(
            data=np.stack([sources[a][["close"]].to_numpy() for a in ASSETS], axis=1),
            time=bars.timestamp_ms.to_numpy(),
            assets=np.array(ASSETS),
            fields=np.array(["close"]),
        )
        expected = CurrencyStrength().batch(tensor, {}).data[:, 0, 0]
        np.testing.assert_allclose(featured.strength, expected)
        self.assertEqual(featured.timestamp_ms.tolist(), bars.timestamp_ms.tolist())

    def test_gap_invalidates_only_current_and_later_decisions_that_day(self):
        bars, sources = fixture()
        complete = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        sources[ASSETS[0]] = sources[ASSETS[0]].loc[lambda f: f.timestamp_ms != START + 2 * STEP]
        missing = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        np.testing.assert_allclose(missing.strength.iloc[:3], complete.strength.iloc[:3])
        self.assertTrue(missing.strength.iloc[3:].isna().all())
        self.assertEqual(missing.timestamp_ms.tolist(), bars.timestamp_ms.tolist())

    def test_all_sources_missing_same_bar_is_detected(self):
        bars, sources = fixture()
        sources = {a: f.loc[f.timestamp_ms != START + 2 * STEP] for a, f in sources.items()}
        featured = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        self.assertEqual(featured.indicators_available.tolist(), [0, 1, 1, 0, 0, 0, 0, 0, 0])

    def test_missing_history_invalidates_session_and_next_complete_day_recovers(self):
        bars, sources = fixture()
        next_bars, next_sources = fixture()
        next_bars.timestamp_ms += DAY
        for frame in next_sources.values():
            frame.timestamp_ms += DAY
        bars = pd.concat([bars.iloc[2:], next_bars], ignore_index=True)
        sources = {
            a: pd.concat([f.iloc[2:], next_sources[a]], ignore_index=True)
            for a, f in sources.items()
        }
        featured = build_feature_frame(
            bars=bars, strategy=strategy(), timeframe="M5", feature_bars=sources
        )
        self.assertTrue(
            (featured.loc[featured.timestamp_ms < START + DAY, "indicators_available"] == 0).all()
        )
        self.assertTrue(
            (featured.loc[featured.timestamp_ms >= START + DAY, "indicators_available"] == 1).all()
        )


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

    def compare(self, bars, model=None):
        model = model or self.model()
        expected = build_feature_frame(bars=bars, strategy=model, timeframe="M5")
        stream = SourceFeatureStream(bars=bars, strategy=model, timeframe="M5", feature_bars={})
        actual = [stream.update(int(t)) for t in bars.timestamp_ms]
        np.testing.assert_allclose([row["captured"] for row in actual], expected.captured)
        self.assertEqual(
            [row["indicators_available"] for row in actual], expected.indicators_available.tolist()
        )
        return expected

    def test_capture_is_causal_and_resets_each_day(self):
        times = START + np.array([0, 1, 2, 3, 4, 288, 289, 290, 291]) * STEP
        bars = candles("TEST", times, np.arange(len(times)) + 10.0)
        result = self.compare(bars)
        np.testing.assert_allclose(
            result.captured, [np.nan, np.nan, 12, 12, 12, np.nan, np.nan, 17, 17]
        )
        changed = bars.copy()
        changed.loc[changed.timestamp_ms > START + 2 * STEP, "close"] = 999
        np.testing.assert_allclose(
            self.compare(changed).captured.iloc[:5], result.captured.iloc[:5]
        )

    def test_missing_or_invalid_cutoff_does_not_capture_a_later_value(self):
        for close in ([10, 11, np.nan, 13], [10, 11, np.inf, 13]):
            with self.subTest(close=close):
                bars = candles("TEST", START + np.arange(4) * STEP, close)
                self.assertTrue(self.compare(bars).captured.isna().all())
        bars = candles("TEST", START + np.array([0, 1, 3, 4]) * STEP, [10, 11, 13, 14])
        self.assertTrue(self.compare(bars).captured.isna().all())

    def test_invalid_input_after_capture_does_not_change_captured_value(self):
        bars = candles("TEST", START + np.arange(5) * STEP, [10, 11, 12, np.nan, 14])
        np.testing.assert_allclose(self.compare(bars).captured, [np.nan, np.nan, 12, 12, 12])

    def test_capture_must_align_with_timeframe(self):
        bars, _ = fixture()
        with self.assertRaisesRegex(ValueError, "align"):
            self.compare(bars, self.model(16))
        for value in (0, 1440, True, 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "capture_at"):
                self.model(cast(int, value))

    def test_aggregate_capture_uses_history_before_first_execution_bar(self):
        bars, sources = fixture()
        original = strategy()
        captured = replace(
            original,
            indicator_requirements=(
                replace(original.indicator_requirements[0], capture_at_utc_minute=15),
            ),
        )
        raw = build_feature_frame(
            bars=bars, strategy=original, timeframe="M5", feature_bars=sources
        )
        expected_value = raw.loc[raw.timestamp_ms == START + 2 * STEP, "strength"].iloc[0]
        later = bars.loc[bars.timestamp_ms >= START + 4 * STEP]
        batch = build_feature_frame(
            bars=later, strategy=captured, timeframe="M5", feature_bars=sources
        )
        stream = SourceFeatureStream(
            bars=later, strategy=captured, timeframe="M5", feature_bars=sources
        )
        np.testing.assert_allclose(batch.strength, expected_value)
        np.testing.assert_allclose(
            [stream.update(int(t))["strength"] for t in later.timestamp_ms], expected_value
        )


class SymbolOutputSelectionTests(unittest.TestCase):
    def test_symbol_mapping_selects_same_aggregate_output_in_batch_and_stream(self):
        bars, sources = fixture()
        original = strategy()
        requirement = original.indicator_requirements[0]
        mapped = replace(
            original,
            indicator_requirements=(
                replace(requirement, output_key=None, output_key_by_symbol={"TEST": "EUR"}),
            ),
        )
        batch = build_feature_frame(
            bars=bars, strategy=mapped, timeframe="M5", feature_bars=sources
        )
        stream = SourceFeatureStream(
            bars=bars, strategy=mapped, timeframe="M5", feature_bars=sources
        )
        np.testing.assert_allclose(
            [stream.update(int(t))["strength"] for t in bars.timestamp_ms], batch.strength
        )
