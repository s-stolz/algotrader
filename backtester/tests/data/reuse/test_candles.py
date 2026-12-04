import unittest

import pandas as pd
from app.input_cache import WorkerInputCache
from data.reuse.candles import CachedCandles
from data.reuse.planning import candle_group
from tests.app.test_backtest_child import _request
from tests.data.reuse.fixtures import run_cache


class CachedCandleTests(unittest.TestCase):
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

    def test_shorter_warmup_uses_predecessors_before_cached_market_closure(self):
        owner = WorkerInputCache()
        group = candle_group(_request(), "AAPL", "M1")
        minute = 60_000
        calls = []

        class Source:
            def fetch_bars(self, *, start_ms, end_ms, limit=None, **kwargs):
                calls.append((start_ms, end_ms, limit))
                times = [
                    i * minute
                    for i in [3, 4, 5, 6, 7, 13, 14]
                    if (start_ms is None or i * minute >= start_ms) and i * minute < end_ms
                ]
                if limit:
                    times = times[-limit:]
                return pd.DataFrame(
                    dict(timestamp_ms=times, open=1.0, high=2.0, low=0.0, close=1.0, volume=1.0)
                )

        def load(cache, start, end, count=None):
            return CachedCandles(Source(), cache).fetch_bars(
                symbol="AAPL", timeframe="M1", start_ms=start, end_ms=end, limit=count
            )

        with run_cache(owner, 0, {group: 1}) as first:
            load(first, None, 10 * minute, 5)
            load(first, 10 * minute, 15 * minute)
        with run_cache(owner, 1, {}) as second:
            self.assertEqual(
                list(load(second, None, 14 * minute, 3).timestamp_ms // minute), [6, 7, 13]
            )
            self.assertEqual(second.counts.candle_requests, 0)
        self.assertEqual(len(calls), 2)
