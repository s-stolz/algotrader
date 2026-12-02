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
