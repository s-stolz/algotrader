import unittest

import numpy as np
from indicator_engine.core.bars import BarTensor
from indicator_engine.indicators.rsi import RSI


class RSITests(unittest.TestCase):
    def test_rsi_increasing_series_hits_100_after_warmup(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]], [[3.0]], [[4.0]]], dtype=np.float64),
            time=np.array([1000, 2000, 3000, 4000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        out = RSI().batch(bar, {"length": 2, "source": "close"})
        values = out.data[:, 0, 0]

        self.assertTrue(np.isnan(values[0]))
        self.assertTrue(np.isnan(values[1]))
        self.assertAlmostEqual(values[2], 100.0)
        self.assertAlmostEqual(values[3], 100.0)

    def test_rsi_returns_all_nan_when_not_enough_history(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]], [[3.0]]], dtype=np.float64),
            time=np.array([1000, 2000, 3000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        out = RSI().batch(bar, {"length": 3, "source": "close"})
        self.assertTrue(np.isnan(out.data[:, 0, 0]).all())

    def test_batch_preserves_non_timestamp_time_coordinates(self) -> None:
        bars = BarTensor(
            np.arange(4.0)[:, None, None],
            np.array(["one", "two", "three", "four"]),
            np.array(["A"]),
            np.array(["close"]),
        )
        result = RSI().batch(bars, {"length": 2})
        np.testing.assert_array_equal(result.coords["time"], bars.time)
        self.assertEqual(result.data[-1].item(), 100.0)

    def test_seed_history_uses_wilder_decay(self) -> None:
        for length, predecessors in [(1, 1), (14, 201), (200, 2957)]:
            plan = RSI.spec.plan_history(start_ms=0, params={"length": length})
            self.assertEqual(plan.predecessor_bars, predecessors)
            if length > 1:
                decay = 1 - 1 / length
                self.assertLessEqual(decay ** (predecessors - length), 1e-6)
                self.assertGreater(decay ** (predecessors - length - 1), 1e-6)

    def test_bounded_seed_limits_the_remaining_gain_and_loss_discrepancy(self) -> None:
        indicator = RSI()
        params = {"length": 14}
        count = indicator.spec.plan_history(start_ms=0, params=params).predecessor_bars
        prices = np.r_[np.arange(30) * 12.0, 300 + np.sin(np.arange(count + 1))]

        def averages(values):
            bars = BarTensor(
                values[:, None, None], np.arange(len(values)), np.array(["A"]), np.array(["close"])
            )
            _, state = indicator.batch_with_state(bars, params)
            assert state is not None
            return state["latest"][1:, 0]

        seed_error = np.abs(averages(prices[:45]) - averages(prices[30:45]))
        final_error = np.abs(averages(prices) - averages(prices[30:]))
        self.assertTrue(np.all(seed_error > 0))
        np.testing.assert_array_less(final_error, 1e-6 * seed_error)

    def test_uptrend_and_pullback_retains_smoothed_gains_on_live_updates(self) -> None:
        from indicator_engine import HistoryPolicy, ParamGrid, get_update_engine

        params = {"length": 14, "source": "open"}
        trend = np.r_[100 + np.arange(75), 175 - 0.3 * np.arange(15)]
        engine = get_update_engine(history=HistoryPolicy(mode="rolling", max_rows=15))
        engine.register_indicator("rsi", "M1", ["A"], ["open"], ParamGrid(params))
        for pos, price in enumerate(trend):
            timestamp = pos * 60_000
            # Include revisions on the first ready candle and on each later candle.
            engine.on_bar("M1", timestamp, np.array([[price + 50]]))
            result = engine.on_bar("M1", timestamp, np.array([[price]]))
        self.assertAlmostEqual(result["rsi"].data.item(), 64.65563, places=5)

    def test_length_one_revision_and_flat_price(self) -> None:
        rsi = RSI()
        params = {"length": 1}
        bar = BarTensor(
            np.array([[[4.0]], [[4.0]]]), np.array([0, 60000]), np.array(["A"]), np.array(["close"])
        )
        result, state = rsi.batch_with_state(bar, params)
        assert state is not None
        self.assertEqual(result.data[-1].item(), 100.0)
        for price, expected in [(3.0, 0.0), (5.0, 100.0)]:
            state, latest = rsi.update(
                state, new_row=np.array([[price]]), asset_mask=np.array([True]), timestamp_ms=60000
            )
            self.assertEqual(latest.item(), expected)

    def test_rsi_raises_for_non_positive_length(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]], [[3.0]]], dtype=np.float64),
            time=np.array([1000, 2000, 3000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        with self.assertRaises(ValueError):
            RSI().batch(bar, {"length": 0, "source": "close"})


if __name__ == "__main__":
    unittest.main()
