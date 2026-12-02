import unittest

import numpy as np
from indicator_engine.core.bars import BarTensor
from indicator_engine.indicators.atr import ATR


class ATRTests(unittest.TestCase):
    def test_seed_gaps_wilder_smoothing_and_same_bar_revision(self):
        rows = np.array([[10, 8, 9], [15, 14, 15], [12, 9, 11], [14, 10, 13]], dtype=float)
        bars = BarTensor(
            rows[:, None, :], np.arange(4), np.array(["X"]), np.array(["high", "low", "close"])
        )
        atr = ATR()
        result, state = atr.batch_with_state(bars, {"length": 3})
        # True ranges 2, 6, 6, 4. The third bar seeds the average.
        np.testing.assert_allclose(result.data[:, 0, 0], [np.nan, np.nan, 14 / 3, 40 / 9])
        assert state is not None
        _, revised = atr.update(
            state,
            new_row=np.array([[16, 10, 15]]),
            asset_mask=np.array([True]),
            timestamp_ms=bars.timestamp_ms(-1),
        )
        self.assertAlmostEqual(revised.item(), 46 / 9)

    def test_partial_asset_updates_only_retain_values_within_the_same_candle(self):
        from indicator_engine import ParamGrid, get_update_engine

        engine = get_update_engine()
        engine.register_indicator(
            "atr", "M1", ["A", "B"], ["high", "low", "close"], ParamGrid({"length": 1})
        )
        initial = np.array([[10.0, 9.0, 10.0], [20.0, 18.0, 20.0]])
        engine.on_bar("M1", 0, initial)
        current = np.array([[12.0, 9.0, 11.0], [24.0, 20.0, 22.0]])
        first = engine.on_bar("M1", 60000, current, asset_mask=np.array([True, False]))
        np.testing.assert_allclose(first["atr"].data.flatten(), [3.0, np.nan])
        revision = engine.on_bar("M1", 60000, current, asset_mask=np.array([False, True]))
        np.testing.assert_allclose(revision["atr"].data.flatten(), [3.0, 4.0])
