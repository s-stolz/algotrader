import unittest
from unittest.mock import patch

import pandas as pd
from app.backtest_definitions import order_candidates
from app.input_cache import WorkerInputCache
from data.indicators import build_feature_frame
from data.reuse.planning import candle_group, indicator_group, plan_inputs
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

    def test_indicator_lifetime_ends_at_last_run_with_matching_warmup(self):
        from strategies.examples.sma_crossover import build_sma_crossover_strategy

        request = _request()
        rows = [{"market": {"symbol_id": 1}, "timeframe": "M1", "request": {}} for _ in range(4)]
        strategies = [
            build_sma_crossover_strategy(fast_window=2, slow_window=slow) for slow in (10, 10, 5, 5)
        ]
        order_candidates(rows, {i: plan_inputs(request, s) for i, s in enumerate(strategies)}, True)
        fast = indicator_group(request, strategies[0].indicator_requirements[0])
        candles = candle_group(request, request.symbols[0], request.timeframe)
        lifetimes = [row["request"].get("input_reuse_until", {}) for row in rows]
        self.assertEqual([future.get(fast) for future in lifetimes], [1, None, 3, None])
        self.assertEqual([future.get(candles) for future in lifetimes], [3, 3, 3, None])
