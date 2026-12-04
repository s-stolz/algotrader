"""Small cross-process checks for the production Run input cache."""

import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from multiprocessing.shared_memory import SharedMemory
from unittest.mock import patch

import pandas as pd
from app.backtest_child import (
    CompactBacktestResult,
    ProcessBacktestChildExecutor,
    execute_backtest_child,
)
from app.input_cache import WorkerInputCache
from data.indicators import build_feature_frame
from data.reuse.candles import CachedCandles
from data.reuse.planning import candle_group, plan_inputs
from data.reuse.shared import RunCache, active_cache
from domain.enums import AllowedDirections, BacktestEngine
from domain.types import BacktestRequestSnapshot
from strategies.registry import resolve_submitted_strategy
from tests.app.test_backtest_child import _bars, _request


def run_fixture(snapshot):
    request = snapshot.to_request()
    is_hit = request.execution.allowed_directions == AllowedDirections.LONG_ONLY

    class Source:
        def fetch_bars(self, **kwargs):
            if is_hit:
                raise AssertionError("Cache hit fetched candles")
            return _bars()

    if is_hit:
        target = (
            "data.feature_stream.EventDrivenFeatureStream._register_requirement"
            if request.engine == BacktestEngine.EVENT_DRIVEN
            else "indicator_engine.run"
        )
        with patch(target, side_effect=AssertionError("Cache hit calculated an indicator")):
            return execute_backtest_child(snapshot, data_adapter=Source())
    return execute_backtest_child(snapshot, data_adapter=Source())


@contextmanager
def run_cache(owner, ordinal, future):
    allocation = owner.begin("experiment", ordinal, future)
    assert allocation is not None
    allocation.start()
    cache = RunCache(allocation.lease, _request())
    token = active_cache.set(cache)
    try:
        yield cache
    finally:
        active_cache.reset(token)
        allocation.disconnect()
        allocation.finish(tuple(cache.completed))
        cache.close()


class WorkerInputCacheTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "requires Linux child supervision")
    def test_fresh_run_reuses_candles_and_indicators_and_preserves_simulation(self):
        for engine in (BacktestEngine.VECTORIZED, BacktestEngine.EVENT_DRIVEN):
            with self.subTest(engine=engine):
                request = replace(_request(), engine=engine)
                groups = plan_inputs(request, resolve_submitted_strategy(request.strategy)).groups
                first = BacktestRequestSnapshot.from_request(request)
                first = replace(
                    first, payload={**first.payload, "input_reuse_until": dict.fromkeys(groups, 1)}
                )
                executor = ProcessBacktestChildExecutor(execute_fn=run_fixture)
                producer = executor.execute(first, backtest_id="bt", run_ordinal=0)
                assert isinstance(producer, CompactBacktestResult), producer
                self.assertEqual(len(producer.completed_inputs), 3)
                second = BacktestRequestSnapshot.from_request(
                    replace(
                        request,
                        execution=replace(
                            request.execution, allowed_directions=AllowedDirections.LONG_ONLY
                        ),
                    )
                )
                hit = executor.execute(second, backtest_id="bt", run_ordinal=1)
                assert isinstance(hit, CompactBacktestResult), hit
                assert hit.reuse_counts is not None
                self.assertEqual(hit.reuse_counts.candle_requests, 0)
                self.assertEqual(hit.reuse_counts.indicator_hits, 2)

                class Source:
                    def fetch_bars(self, **kwargs):
                        return _bars()

                for snapshot, result in [(first, producer), (second, hit)]:
                    baseline = execute_backtest_child(snapshot, data_adapter=Source())
                    assert isinstance(baseline, CompactBacktestResult)
                    self.assertEqual(result.to_result(), baseline.to_result())
                for entry in producer.completed_inputs:
                    with self.assertRaises(FileNotFoundError):
                        SharedMemory(name=entry.name)

    def test_overlapping_ranges_fetch_only_missing_intervals_including_empty_gaps(self):
        owner = WorkerInputCache()
        group = candle_group(_request(), "AAPL", "M1")
        calls = []

        class Source:
            def fetch_bars(self, *, start_ms, end_ms, **kwargs):
                calls.append((start_ms, end_ms))
                prices = [v for v in (0, 60_000, 240_000) if start_ms <= v < end_ms]
                return pd.DataFrame(
                    dict(timestamp_ms=prices, open=1.0, high=2.0, low=0.0, close=1.0, volume=1.0)
                )

        def fetch(cache, start, end):
            bars = CachedCandles(Source(), cache).fetch_bars(
                symbol="AAPL", timeframe="M1", start_ms=start, end_ms=end, exchange="NASDAQ"
            )
            return bars.timestamp_ms.tolist()

        with run_cache(owner, 0, {group: 2}) as first:
            self.assertEqual(fetch(first, 120_000, 240_000), [])
        with run_cache(owner, 1, {group: 2}) as second:
            self.assertEqual(fetch(second, 0, 300_000), [0, 60_000, 240_000])
        with run_cache(owner, 2, {}) as third:
            self.assertEqual(fetch(third, 60_000, 300_000), [60_000, 240_000])
        self.assertEqual(calls, [(120_000, 240_000), (0, 120_000), (240_000, 300_000)])

    def test_overlapping_aggregate_reads_follow_the_accessor_view_fallback(self):
        owner = WorkerInputCache()
        group = candle_group(_request(), "AAPL", "M30")
        step = 1_800_000
        calls = []

        class Source:
            def fetch_bars(self, *, start_ms, end_ms, **kwargs):
                calls.append((start_ms // step, end_ms // step))
                view = [2 * step] if start_ms <= 2 * step < end_ms else []
                times = view or list(range(start_ms, end_ms, step))
                frame = pd.DataFrame(
                    dict(timestamp_ms=times, open=1.0, high=1.0, low=1.0, close=1.0, volume=1.0)
                )
                frame.attrs["materialized"] = bool(view)
                return frame

        def load(cache, start, end):
            frame = CachedCandles(Source(), cache).fetch_bars(
                symbol="AAPL", timeframe="M30", start_ms=start * step, end_ms=end * step
            )
            return list(frame.timestamp_ms // step)

        with run_cache(owner, 0, {group: 2}) as first:
            self.assertEqual(load(first, 1, 3), [2])
        with run_cache(owner, 1, {group: 2}) as second:
            self.assertEqual(load(second, 0, 3), [2])
        with run_cache(owner, 2, {}) as third:
            self.assertEqual(load(third, 0, 2), [0, 1])
        self.assertEqual(calls, [(1, 3), (0, 1), (1, 2)])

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

    def test_pause_keeps_entries_and_cancelled_future_consumers_release_them(self):
        owner = WorkerInputCache()
        with run_cache(owner, 0, {"sma": 2}) as cache:
            allocation = cache.allocate("sma", (), (2,))
            assert allocation is not None
            entry, values = allocation
            values[:] = [1, 2]
            cache.completed.append(entry)
        self.assertIsNone(owner.begin("another experiment", 1, {}))
        owner.reconcile({}, lambda _: 2)
        retained = SharedMemory(name=entry.name)
        retained.close()
        owner.reconcile({}, lambda _: None)
        with self.assertRaises(FileNotFoundError):
            SharedMemory(name=entry.name)

    def test_capacity_and_incomplete_writes_are_cache_misses(self):
        owner = WorkerInputCache()
        owner.budget = 16
        with run_cache(owner, 0, {"sma": 2}) as cache:
            pending = cache.allocate("sma", (), (2,))
            assert pending is not None
            self.assertIsNone(cache.allocate("sma", (), (2,)))
            self.assertEqual(cache.counts.capacity_misses, 1)
        with self.assertRaises(FileNotFoundError):
            SharedMemory(name=pending[0].name)
        with run_cache(owner, 1, {"sma": 2}) as cache:
            self.assertIsNone(cache.find("sma", ()))
            self.assertIsNotNone(cache.allocate("sma", (), (2,)))
