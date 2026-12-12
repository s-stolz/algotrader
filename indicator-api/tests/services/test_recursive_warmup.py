import asyncio
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from app.schemas_live import LiveIndicatorStreamRequest
from app.services.candle_cache import CandleCache
from app.services.historical_indicator_service import run_historical_indicator
from app.services.live_indicator_manager import LiveIndicatorManager
from indicator_engine import run
from indicator_engine.defaults import get_registry

from tests.live_market_fixtures import live_market_resolver, subscribed_candle_redis

CASES = (
    (9, "atr", {}),
    (6, "ema", {"window": 200, "source": "open"}),
    (2, "rsi", {"source": "open"}),
    (4, "macd", {"source": "open"}),
    (3, "bbands", {"ma_mode": "EMA", "source": "open"}),
)


class RollingWarmupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        prices = 120 - np.arange(2000) / 100 + 5 * np.sin(np.arange(2000) / 12)
        self.frame = pd.DataFrame(
            {field: prices for field in ("volume", "low", "close", "high", "open")},
            index=pd.date_range("2026-01-01", periods=len(prices), freq="1min", tz="UTC"),
        )
        self.frame["close"] = 100.0
        clock = patch("app.services.candle_cache.time.time", return_value=1_800_000_001.0)
        clock.start()
        self.addCleanup(clock.stop)
        self.market = dict(symbol="BTCUSD", exchange="BROKER", timeframe="M1")

    async def fetch(self, *, start_ms, end_ms, limit, **kwargs):
        frame = self.frame
        if start_ms is not None:
            frame = frame.loc[frame.index >= pd.Timestamp(start_ms, unit="ms", tz="UTC")]
        if end_ms is not None:
            frame = frame.loc[frame.index < pd.Timestamp(end_ms, unit="ms", tz="UTC")]
        return frame.tail(limit) if limit else frame

    async def history(self, cache, indicator_id, params, start_ms, limit):
        with patch("app.services.historical_indicator_service.get_candles", side_effect=self.fetch):
            response = await run_historical_indicator(
                **self.market,
                indicator_id=indicator_id,
                custom_parameters=params,
                start_ms=start_ms,
                end_ms=None,
                limit=limit,
                market_id=1,
                candle_cache=cache,
            )
        return response["data"]["indicator_data"]

    async def test_range_after_market_closure_counts_available_predecessors(self):
        start = self.frame.index[-1] + pd.Timedelta(days=3)
        self.frame.loc[start] = self.frame.iloc[-1]
        for indicator_id, name, params in CASES:
            with self.subTest(name=name):
                spec = get_registry().get(name).spec
                predecessors = spec.plan_history(start_ms=0, params=params).predecessor_bars
                points = await self.history(
                    CandleCache(), indicator_id, params, start.value // 1_000_000, 1
                )
                self.assertEqual(len(points), 1)
                expected = run(name, self.frame.tail(predecessors + 1), params).iloc[-1]
                self.assert_values(points[0], expected)

    async def test_short_history_still_displays_after_minimum_readiness(self):
        for indicator_id, name, params in CASES:
            with self.subTest(name=name):
                ready = get_registry().get(name).spec.warmup(params)
                frame = self.frame.head(ready + 1)
                with patch.object(self, "frame", frame):
                    points = await self.history(CandleCache(), indicator_id, params, None, 500)
                    await self.check_stream(indicator_id, name, params, from_chart=False)
                self.assertEqual(len(points), 2)

    def assert_values(self, point, expected):
        for key, value in expected.items():
            np.testing.assert_allclose(point[key], value, rtol=1e-12, atol=1e-9, err_msg=str(key))

    async def test_live_cold_start_and_chart_handoff(self):
        for indicator_id, name, params in CASES:
            for from_chart in (False, True):
                with self.subTest(name=name, from_chart=from_chart):
                    await self.check_stream(indicator_id, name, params, from_chart)

    async def check_stream(self, indicator_id, name, params, from_chart):
        cache = CandleCache()
        spec = get_registry().get(name).spec
        prior_count = spec.plan_history(start_ms=0, params=params).predecessor_bars
        if from_chart:
            points = await self.history(cache, indicator_id, params, None, 500)
            baseline = self.frame.tail(prior_count + 500).copy()
            self.assert_values(points[-1], run(name, baseline, params).iloc[-1])
        else:
            baseline = self.frame.tail(prior_count + 1).copy()

        queue = asyncio.Queue()

        async def read(*args, **kwargs):
            return await queue.get()

        redis = subscribed_candle_redis(read)
        manager = LiveIndicatorManager(cache, live_market_resolver("BTCUSD"))
        manager._redis = redis
        try:
            with patch(
                "app.services.live_indicator_manager.get_candles", side_effect=self.fetch
            ) as fetch:
                response = await manager.start_stream(
                    LiveIndicatorStreamRequest(
                        **self.market,
                        account_id="123",
                        market_id=1,
                        indicator_id=indicator_id,
                        parameters=params,
                    )
                )
                self.assertEqual(response.warmup.required_bars, prior_count + 1)
                self.assertEqual(response.warmup.seeded_bars, len(baseline))
                if from_chart:
                    fetch.assert_not_awaited()
                else:
                    assert fetch.await_args is not None
                    self.assertEqual(fetch.await_args.kwargs["limit"], prior_count + 1)
            final_time = baseline.index[-1]
            for i, offset in enumerate((0, 0, 1)):
                ts = final_time + pd.Timedelta(minutes=offset)
                price = 111.0 + i
                high, low = price + 5, price - 20
                baseline.loc[ts, ["open", "high", "low", "close", "volume"]] = [
                    price,
                    high,
                    low,
                    100,
                    1,
                ]
                timestamp_ms = ts.value // 1_000_000
                fields = dict(
                    t=str(timestamp_ms), o=str(price), c="100", h=str(high), l=str(low), v="1"
                )
                await queue.put([("candles", [(str(i), fields)])])
                async with asyncio.timeout(2):
                    while redis.xadd.await_count <= i:
                        await asyncio.sleep(0)
                self.assert_values(
                    json.loads(redis.xadd.await_args.args[1]["d"]),
                    run(name, baseline, params).iloc[-1],
                )
        finally:
            await manager.shutdown()
