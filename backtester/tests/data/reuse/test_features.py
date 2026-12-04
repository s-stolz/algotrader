import unittest
from unittest.mock import patch

import pandas as pd
from app.input_cache import WorkerInputCache
from data.indicators import build_feature_frame
from data.reuse.planning import plan_inputs
from tests.app.test_backtest_child import _bars, _request
from tests.data.reuse.fixtures import run_cache


class CachedFeatureTests(unittest.TestCase):
    def test_feature_reuse_is_per_calculation_and_respects_the_actual_warmup(self):
        from indicator_engine import run
        from strategies.examples.sma_crossover import build_sma_crossover_strategy

        bars = _bars()
        owner = WorkerInputCache()
        first_strategy = build_sma_crossover_strategy(fast_window=2, slow_window=4)
        second_strategy = build_sma_crossover_strategy(fast_window=3, slow_window=4)
        future = dict.fromkeys(plan_inputs(_request(), first_strategy).groups, 2)
        with run_cache(owner, 0, future):
            build_feature_frame(bars=bars, strategy=first_strategy)
        with run_cache(owner, 1, future), patch("indicator_engine.run", wraps=run) as compute:
            result = build_feature_frame(bars=bars, strategy=second_strategy)
            self.assertEqual(compute.call_count, 1)
            self.assertEqual(compute.call_args.args[2]["window"], 3)
        pd.testing.assert_frame_equal(
            result, build_feature_frame(bars=bars, strategy=second_strategy)
        )
        shorter = bars.iloc[1:]
        with run_cache(owner, 2, {}), patch("indicator_engine.run", wraps=run) as compute:
            build_feature_frame(bars=shorter, strategy=first_strategy)
            self.assertEqual(compute.call_count, 2)
