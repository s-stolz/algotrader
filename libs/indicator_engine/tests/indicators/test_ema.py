import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from indicator_engine import run
from indicator_engine.core.history import MAX_SEED_INFLUENCE, HistoryPolicy
from indicator_engine.core.params import ParamGrid
from indicator_engine.defaults import get_update_engine
from indicator_engine.indicators.ema import EMA


class EMATests(unittest.TestCase):
    def test_registered_ema_values_warmup_source_and_streaming_parity(self) -> None:
        frame = pd.DataFrame({"close": [1.0, 2.0, 4.0, 8.0], "open": [2.0, 4.0, 8.0, 16.0]})
        result = run("ema", frame, {"window": 3, "source": "open"})
        expected = [np.nan, np.nan, 5.5, 10.75]
        np.testing.assert_allclose(result["ema"], expected, equal_nan=True)
        engine = get_update_engine(history=HistoryPolicy(mode="rolling", max_rows=50))
        engine.register_indicator(
            indicator_id="ema",
            timeframe="M1",
            assets=["TEST"],
            fields=["open"],
            param_grid=ParamGrid({"window": 3, "source": "open"}),
        )
        streamed = []
        for i, value in enumerate(frame["open"]):
            engine.on_bar("M1", (i + 1) * 60_000, np.array([[99.0]]))
            tensor = engine.on_bar("M1", (i + 1) * 60_000, np.array([[value]]))["ema"]
            streamed.append(float(tensor.data[0, 0, 0, 0]))
        np.testing.assert_allclose(streamed, expected, equal_nan=True)

    def test_history_bounds_seed_influence_independently_of_readiness(self) -> None:
        for window in (2, 10, 200, 1000):
            params = {"window": window}
            count = EMA.spec.plan_history(start_ms=0, params=params).predecessor_bars
            retention = 1 - 2 / (window + 1)
            self.assertLessEqual(retention**count, MAX_SEED_INFLUENCE)
            self.assertGreater(retention ** (count - 1), MAX_SEED_INFLUENCE)
            self.assertEqual(EMA.spec.warmup(params), window)
        self.assertEqual(
            EMA.spec.plan_history(start_ms=0, params={"window": 1}).predecessor_bars, 0
        )

    def test_tightening_accuracy_extends_history_without_delaying_readiness(self) -> None:
        for tolerance, expected in ((0.01, 461), (0.0001, 922), (0.000001, 1382)):
            with patch("indicator_engine.indicators.ema.MAX_SEED_INFLUENCE", tolerance):
                params = {"window": 200}
                self.assertEqual(
                    EMA.spec.plan_history(start_ms=0, params=params).predecessor_bars, expected
                )
                self.assertEqual(EMA.spec.warmup(params), 200)

    def test_window_one_returns_source_without_warmup(self) -> None:
        result = run("ema", pd.DataFrame({"close": [2.0, 4.0, 1.0]}), {"window": 1})
        np.testing.assert_allclose(result["ema"], [2.0, 4.0, 1.0])
