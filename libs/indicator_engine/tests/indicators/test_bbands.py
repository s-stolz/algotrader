import unittest

import numpy as np
from indicator_engine.core.bars import BarTensor
from indicator_engine.indicators.bbands import BBANDS


class BBandsTests(unittest.TestCase):
    def test_bbands_simple_values_window_2(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]], [[3.0]]], dtype=np.float64),
            time=np.array([1000, 2000, 3000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        out = BBANDS().batch(
            bar,
            {"length": 2, "lower_std": 2.0, "upper_std": 2.0, "source": "close"},
        )
        lower = out.data[:, 0, 0]
        mid = out.data[:, 0, 1]
        upper = out.data[:, 0, 2]

        self.assertTrue(np.isnan(lower[0]))
        self.assertTrue(np.isnan(mid[0]))
        self.assertTrue(np.isnan(upper[0]))

        self.assertAlmostEqual(mid[1], 1.5)
        self.assertAlmostEqual(lower[1], 0.5)
        self.assertAlmostEqual(upper[1], 2.5)

        self.assertAlmostEqual(mid[2], 2.5)
        self.assertAlmostEqual(lower[2], 1.5)
        self.assertAlmostEqual(upper[2], 3.5)

    def _bars(self, prices) -> BarTensor:
        prices = np.asarray(prices, dtype=np.float64)
        return BarTensor(
            data=np.stack([prices * 2, prices], axis=1)[:, np.newaxis, :],
            time=np.arange(len(prices)) * 60_000,
            assets=np.array(["BTCUSD"]),
            fields=np.array(["close", "open"]),
        )

    def test_modes_select_center_and_keep_rolling_population_deviation(self):
        bars = self._bars([30, 25, 20, 10])
        params = {"source": "open", "length": 3, "lower_std": 0.5, "upper_std": 3}
        for mode, center in (("SMA", 55 / 3), ("EMA", 16.875)):
            with self.subTest(mode=mode):
                values = BBANDS().batch(bars, {**params, "ma_mode": mode}).data[:, 0]
                self.assertTrue(np.isnan(values[:2]).all())
                spread = np.std([25, 20, 10])
                np.testing.assert_allclose(
                    values[-1], [center - 0.5 * spread, center, center + 3 * spread]
                )

    def test_warmup_is_bounded_only_for_ema_mode(self):
        for mode, length, expected in (("SMA", 20, 19), ("EMA", 20, 139), ("EMA", 1, 0)):
            plan = BBANDS.spec.plan_history(start_ms=0, params={"ma_mode": mode, "length": length})
            self.assertEqual(plan.predecessor_bars, expected)

    def test_resumed_band_replaces_forming_price_and_midpoint(self):
        indicator = BBANDS()
        for length in (1, 3):
            for size in (length, length + 5):
                prices = [60_000 + i * 0.0001 for i in range(size)]
                bars = self._bars(prices)
                params = {"source": "open", "length": length, "ma_mode": "EMA"}
                _, state = indicator.batch_with_state(bars, params)
                assert state is not None
                for index, price in (
                    (size - 1, 60_000.00001),
                    (size - 1, 60_000.25),
                    (size, 59_999.99),
                ):
                    prices[index:] = [price]
                    expected_bars = self._bars(prices)
                    expected = indicator.batch(expected_bars, params).data[-1]
                    state, values = indicator.update(
                        state,
                        new_row=expected_bars.data[-1],
                        timestamp_ms=int(expected_bars.time[-1]),
                        asset_mask=np.array([True]),
                    )
                    np.testing.assert_array_equal(values, expected)

    def test_bbands_raises_for_non_positive_length(self) -> None:
        bar = BarTensor(
            data=np.array([[[1.0]], [[2.0]]], dtype=np.float64),
            time=np.array([1000, 2000], dtype=np.int64),
            assets=np.array(["EURUSD"], dtype=object),
            fields=np.array(["close"], dtype=object),
        )

        with self.assertRaises(ValueError):
            BBANDS().batch(
                bar,
                {"length": 0, "lower_std": 2.0, "upper_std": 2.0, "source": "close"},
            )


if __name__ == "__main__":
    unittest.main()
