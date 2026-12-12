import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
from app.schemas_live import LiveIndicatorStreamRequest
from app.services.candle_cache import CandleCache
from app.services.live_indicator_manager import LiveIndicatorManager, LiveStreamSpec

from tests.live_market_fixtures import live_market_resolver, subscribed_candle_redis


class LiveCandleCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_for_an_equal_symbol_cannot_seed_another_market(self):
        cache = CandleCache()
        frame = pd.DataFrame(
            {field: [1.0, 2.0, 3.0] for field in ("open", "high", "low", "close", "volume")},
            index=pd.to_datetime([0, 60000, 120000], unit="ms", utc=True),
        )
        cache.put(exchange="BROKER", symbol="BTCUSD", timeframe="M5", candles=frame, market_id=1)
        manager = LiveIndicatorManager(cache)
        spec = LiveStreamSpec("23", "BTCUSD", "M5", 1, "BROKER", {"window": 2}, 2)
        with patch(
            "app.services.live_indicator_manager.get_candles",
            new=AsyncMock(return_value=frame * 10),
        ):
            engine, _, source = await manager._start_rolling(spec)
        self.assertEqual(source, "database")
        result = engine.on_bar("M5", 300000, np.full((1, 5), 40.0))
        self.assertEqual(result["sma"].data[0, 0, 0, 0], 35.0)

    async def test_partial_cold_history_reaches_rsi_readiness_on_the_next_candle(self):
        manager = LiveIndicatorManager(CandleCache())
        spec = LiveStreamSpec("123", "TEST", "M1", 2, "BROKER", {"length": 3}, 1)
        frame = pd.DataFrame(
            {field: [3.0, 2.0, 4.0] for field in ("open", "high", "low", "close", "volume")},
            index=pd.to_datetime([0, 60000, 120000], unit="ms", utc=True),
        )
        with patch(
            "app.services.live_indicator_manager.get_candles", new=AsyncMock(return_value=frame)
        ):
            engine, count, source = await manager._start_rolling(spec)
        self.assertEqual((count, source), (3, "database"))
        for price, expected in ((6.0, 80.0), (1.0, 100.0 / 3.0)):
            output = engine.on_bar("M1", 180000, np.full((1, 5), price))
            self.assertAlmostEqual(output["rsi"].data[0, 0, 0, 0], expected)

    async def test_opening_range_rejects_live_streaming_without_daily_history(self):
        manager = LiveIndicatorManager(CandleCache(), live_market_resolver())
        request = LiveIndicatorStreamRequest(
            market_id=1,
            account_id="123",
            symbol="TEST",
            timeframe="M5",
            indicator_id=7,
            parameters={},
        )
        with self.assertRaisesRegex(ValueError, "opening_range is not supported"):
            await manager.start_stream(request)

    async def test_compact_candles_update_indicator_values(self):
        cache = CandleCache()
        cache.put(
            market_id=1,
            exchange="BROKER",
            symbol="EURUSD",
            timeframe="M1",
            candles=pd.DataFrame(
                dict(
                    open=[1.0, 1.0],
                    high=[1.0, 1.0],
                    low=[1.0, 1.0],
                    close=[1.0, 1.0],
                    volume=[1.0, 1.0],
                ),
                index=pd.to_datetime([-60000, 0], unit="ms", utc=True),
            ),
        )
        queue = asyncio.Queue()

        async def read(*args, **kwargs):
            return await queue.get()

        redis = subscribed_candle_redis(read)
        manager = LiveIndicatorManager(cache, live_market_resolver())
        manager._redis = redis
        request = LiveIndicatorStreamRequest(
            market_id=1,
            account_id="123",
            symbol="EURUSD",
            timeframe="M1",
            indicator_id=1,
            parameters={"window": 2},
        )
        try:
            started = await manager.start_stream(request)
            for i in range(4):
                fields = dict(t=str((i + 1) * 60000), o="1", h="9", l="0", c=str(3 + i * 2), v="1")
                await queue.put([("candles:123:EURUSD:M1", [(str(i + 1) + "-0", fields)])])
            async with asyncio.timeout(2):
                while redis.xadd.await_count < 4:
                    await asyncio.sleep(0)
            self.assertEqual(
                [json.loads(c.args[1]["d"])["sma"] for c in redis.xadd.call_args_list],
                [2.0, 4.0, 6.0, 8.0],
            )
            for call in redis.xadd.call_args_list:
                self.assertEqual(call.args[0], started.redis_stream_key)
                self.assertEqual(set(call.args[1]), {"t", "s", "i", "d", "after"})
        finally:
            await manager.shutdown()

    async def test_custom_market_is_rejected_before_redis_start(self):
        resolver = live_market_resolver()
        resolver.resolve.side_effect = ValueError("Custom markets do not support broker data")
        manager = LiveIndicatorManager(CandleCache(), resolver)
        manager._ensure_redis = AsyncMock()
        with self.assertRaisesRegex(ValueError, "Custom"):
            await manager.start_stream(
                LiveIndicatorStreamRequest(
                    market_id=1,
                    account_id="123",
                    symbol="EURUSD",
                    timeframe="M1",
                    indicator_id=1,
                )
            )
        manager._ensure_redis.assert_not_awaited()
        resolver.dependencies.assert_not_awaited()

    async def test_mismatched_account_is_rejected_before_market_lookup(self):
        resolver = live_market_resolver()
        manager = LiveIndicatorManager(CandleCache(), resolver)
        with self.assertRaisesRegex(ValueError, "connected broker account"):
            await manager.start_stream(
                LiveIndicatorStreamRequest(
                    market_id=1,
                    account_id="456",
                    symbol="EURUSD",
                    timeframe="M1",
                    indicator_id=1,
                )
            )
        resolver.resolve.assert_not_awaited()

    async def test_custom_basket_dependency_is_rejected_before_redis_start(self):
        resolver = live_market_resolver()
        resolver.dependencies.side_effect = ValueError(
            "Live input USDJPY requires one connected broker market"
        )
        manager = LiveIndicatorManager(CandleCache(), resolver)
        manager._ensure_redis = AsyncMock()
        with self.assertRaisesRegex(ValueError, "Live input"):
            await manager.start_stream(
                LiveIndicatorStreamRequest(
                    market_id=1,
                    account_id="123",
                    symbol="EURUSD",
                    timeframe="M1",
                    indicator_id=5,
                )
            )
        manager._ensure_redis.assert_not_awaited()
