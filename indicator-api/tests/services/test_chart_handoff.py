import asyncio
import json
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from app.schemas_live import LiveIndicatorStreamRequest
from app.services.candle_cache import CandleCache
from app.services.live_indicator_manager import LiveIndicatorManager

from tests.live_market_fixtures import live_market_resolver


class ChartHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_cold_sma_publishes_both_retained_minutes_before_next_tick(self):
        previous = int(datetime.fromisoformat("2026-11-20T17:56Z").timestamp() * 1000)
        final = previous + 60000
        # The two expiring closes determine the observed changes in the 200-bar mean.
        old = [61892, 61820.52]
        prices = old + [(59837.94 * 200 - sum(old)) / 198] * 198
        history = pd.DataFrame(
            {k: prices for k in ("open", "high", "low", "close", "volume")},
            index=pd.date_range(
                end=pd.Timestamp(previous - 60000, unit="ms", tz="UTC"), periods=200, freq="min"
            ),
        )

        def encoded(ts, close):
            return json.dumps(dict(t=ts, o=close, h=close, l=close, c=close, v=1))

        async def tail(key, count):
            return [("30-0", {})] if key.startswith("candles:") else []

        block = asyncio.Event()
        redis = Mock(
            xrevrange=AsyncMock(side_effect=tail),
            hgetall=AsyncMock(
                return_value=dict(
                    instrument="10",
                    environment="demo",
                    continuity="session",
                    cursor="30-0",
                    previous=encoded(previous, 58980),
                    current=encoded(final, 58978.52),
                )
            ),
            xadd=AsyncMock(side_effect=["40-0", "41-0"]),
            close=AsyncMock(),
        )

        async def read(*args, **kwargs):
            await block.wait()
            return []

        redis.xread = AsyncMock(side_effect=read)
        manager = LiveIndicatorManager(CandleCache(), live_market_resolver("BTCUSD"))
        manager._redis = redis
        try:
            with patch(
                "app.services.live_indicator_manager.get_candles",
                new=AsyncMock(return_value=history),
            ) as load:
                stream = await manager.start_stream(
                    LiveIndicatorStreamRequest(
                        market_id=1,
                        account_id="123",
                        symbol="BTCUSD",
                        timeframe="M1",
                        indicator_id=1,
                        parameters={"window": 200},
                    )
                )
            assert load.await_args
            self.assertEqual(load.await_args.kwargs["end_ms"], previous)
            snap = manager.get_snapshot(stream.stream_id)
            assert snap
            self.assertEqual(snap["cursor"], "41-0")
            self.assertEqual([p["timestamp_ms"] for p in snap["points"]], [previous, final])
            self.assertEqual(
                [round(p["values"]["sma"], 2) for p in snap["points"]], [59823.38, 59809.17]
            )
            await asyncio.sleep(0)
            self.assertEqual(redis.xread.await_args.args[0], {"candles:123:BTCUSD:M1": "30-0"})
        finally:
            await manager.shutdown()
