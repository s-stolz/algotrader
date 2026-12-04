"""Small cross-process checks for the production Run input cache."""

import sys
import unittest
from dataclasses import replace
from multiprocessing.shared_memory import SharedMemory
from unittest.mock import patch

from app.backtest_child import (
    CompactBacktestResult,
    ProcessBacktestChildExecutor,
    execute_backtest_child,
)
from app.input_cache import WorkerInputCache
from data.reuse.planning import plan_inputs
from domain.enums import AllowedDirections, BacktestEngine
from domain.types import BacktestRequestSnapshot
from strategies.registry import resolve_submitted_strategy
from tests.app.test_backtest_child import _bars, _request
from tests.data.reuse.fixtures import run_cache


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
