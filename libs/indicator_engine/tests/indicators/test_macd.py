import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from indicator_engine import run
from indicator_engine.core.bars import BarTensor
from indicator_engine.core.history import HistoryPolicy
from indicator_engine.core.params import ParamGrid
from indicator_engine.defaults import get_update_engine
from indicator_engine.indicators.macd import MACD


class MACDTests(unittest.TestCase):
    def test_history_bound_matches_cascade_for_equal_and_distinct_periods(self):
        self.assertEqual(MACD.spec.plan_history(start_ms=0, params={}).predecessor_bars, 192)
        for periods in [(1, 1, 1), (5, 5, 5), (26, 12, 9), (1, 3, 20), (50, 200, 9)]:
            params = {"fast": periods[0], "slow": periods[1], "signal": periods[2]}
            fast, slow, signal = (1 - 2 / (n + 1) for n in periods)
            for tolerance in (1e-4, 1e-8):
                with (
                    self.subTest(periods=periods, tolerance=tolerance),
                    patch("indicator_engine.core.history.MAX_SEED_INFLUENCE", tolerance),
                ):
                    k = 0
                    line, signal_bound = 2.0, 2.0
                    while line + signal_bound > tolerance:
                        k += 1
                        line = fast**k + slow**k
                        signal_bound = signal * signal_bound + (1 - signal) * line
                    self.assertEqual(MACD.spec.resolve_input_history(params).predecessor_bars, k)

    def test_bounded_history_agrees_with_full_history_for_all_outputs(self):
        indicator = MACD()
        params = {"fast": 12, "slow": 26, "signal": 9}
        predecessors = indicator.spec.plan_history(start_ms=0, params=params).predecessor_bars
        prices = np.r_[np.linspace(80, 140, 500), 100 + np.sin(np.arange(predecessors + 1))]
        frame = pd.DataFrame({"close": prices})
        _, full_seed = indicator.batch_with_state(
            BarTensor(
                prices[:501, None, None], np.arange(501), np.array(["A"]), np.array(["close"])
            ),
            params,
        )
        assert full_seed is not None
        short_seed = np.array([prices[500], prices[500], 0.0])
        discrepancy = np.max(np.abs(full_seed["latest"][:, 0] - short_seed))
        short = run("macd", frame.tail(predecessors + 1), params).iloc[-1]
        full = run("macd", frame, params).iloc[-1]
        self.assertLessEqual(float(np.max(np.abs(short - full))), discrepancy * 1e-6)

    def test_handoff_revises_last_candle_and_advances_with_selected_source(self):
        params = dict(fast=4, slow=9, signal=4, source="open")
        prices = np.sin(np.arange(65) / 3) + 100
        bars = BarTensor(
            data=np.stack([prices * 2, prices], axis=-1)[:, None, :],
            time=np.arange(65) * 60000,
            assets=np.array(["A"]),
            fields=np.array(["close", "open"]),
        )
        indicator = MACD()
        initial = BarTensor(bars.data[:-1], bars.time[:-1], bars.assets, bars.fields)
        _, state = indicator.batch_with_state(initial, params)
        self.assertIsNotNone(state)
        assert state is not None
        for i, price in ((63, 101.0), (63, 99.0), (64, 102.0)):
            bars.data[i, 0, 1] = price
            state, result = indicator.update(
                state, new_row=bars.data[i], asset_mask=np.array([True]), timestamp_ms=bars.time[i]
            )
            np.testing.assert_allclose(result, indicator.batch(bars, params).data[i], atol=1e-13)

    def test_macd_constant_series_is_nan_during_warmup_then_zero(self) -> None:
        bar = BarTensor(
            data=np.array(
                [[[10.0]], [[10.0]], [[10.0]], [[10.0]], [[10.0]], [[10.0]]],
                dtype=np.float64,
            ),
            time=np.array([1000, 2000, 3000, 4000, 5000, 6000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        out = MACD().batch(bar, {"fast": 2, "slow": 3, "signal": 2, "source": "close"})
        macd = out.data[:, 0, 0]
        signal = out.data[:, 0, 1]
        hist = out.data[:, 0, 2]

        self.assertTrue(np.all(np.isnan(macd[:4])))
        self.assertTrue(np.all(np.isnan(signal[:4])))
        self.assertTrue(np.all(np.isnan(hist[:4])))
        self.assertTrue(np.allclose(macd[4:], 0.0))
        self.assertTrue(np.allclose(signal[4:], 0.0))
        self.assertTrue(np.allclose(hist[4:], 0.0))

    def test_streaming_matches_batch_after_buffer_rollover_and_bar_replacement(self) -> None:
        engine = get_update_engine(history=HistoryPolicy(mode="rolling", max_rows=5))
        params = {"fast": 2, "slow": 3, "signal": 2, "source": "close"}
        engine.register_indicator(
            indicator_id="macd",
            timeframe="M1",
            assets=["A", "B"],
            fields=["close"],
            param_grid=ParamGrid(params),
        )
        rows = []
        for i in range(30):
            row = [10.0 + (i % 7), 20.0 - (i % 5)]
            if i == 12:
                row[0] = np.nan
            timestamp = (i + 1) * 60_000
            engine.on_bar("M1", timestamp, np.array([[99.0], [99.0]]))
            tensor = engine.on_bar("M1", timestamp, np.asarray(row)[:, np.newaxis])["macd"]
            rows.append(row)
            for asset_idx in range(2):
                batch = run("macd", pd.DataFrame({"close": [r[asset_idx] for r in rows]}), params)
                np.testing.assert_allclose(
                    tensor.data[0, asset_idx, :, 0],
                    batch.iloc[-1].to_numpy(),
                    equal_nan=True,
                    atol=1e-14,
                )

    def test_macd_raises_for_unknown_source_field(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]], [[3.0]]], dtype=np.float64),
            time=np.array([1000, 2000, 3000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        with self.assertRaises(KeyError):
            MACD().batch(bar, {"fast": 2, "slow": 3, "signal": 2, "source": "open"})


if __name__ == "__main__":
    unittest.main()
