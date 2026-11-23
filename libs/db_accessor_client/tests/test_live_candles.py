import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from db_accessor_client.live_candles import CandleFeed, bucket_start


class CandleFeedTests(unittest.IsolatedAsyncioTestCase):
    def feed(self, timeframe="M1"):
        market = dict(
            symbol_id=7,
            broker_account_id=1,
            broker_environment="demo",
            broker_symbol_id=10,
            symbol="TEST",
            exchange="FX",
        )
        redis = Mock(xrevrange=AsyncMock(return_value=[("7-0", {})]), hgetall=AsyncMock())
        return CandleFeed(redis, market, timeframe), redis

    def fields(self, t, c=1):
        return dict(t=t, o=c, h=c, l=c, c=c, v=c)

    def snapshot(self, cursor, previous, current):
        return dict(
            instrument="10",
            environment="demo",
            continuity="one",
            cursor=cursor,
            previous=json.dumps(previous),
            current=json.dumps(current),
        )

    async def test_trim_rejoins_absolute_latest_and_rejects_foreign_tail(self):
        feed, redis = self.feed()
        redis.hgetall.return_value = self.snapshot("7-0", self.fields(60000), self.fields(120000))
        self.assertEqual((await feed.snapshot()).cursor, "7-0")
        redis.hgetall.return_value = self.snapshot("9-0", self.fields(180000), self.fields(240000))
        redis.xread = AsyncMock(
            return_value=[
                (
                    feed.key,
                    [
                        (
                            "9-0",
                            dict(
                                self.fields(240000),
                                after="8-0",
                                instrument="10",
                                environment="demo",
                                continuity="one",
                            ),
                        )
                    ],
                )
            ]
        )
        updates = feed.changes(count=100, block=1)
        batch = await anext(updates)
        self.assertTrue(batch.snapshot)
        self.assertEqual(
            (batch.cursor, [c["timestamp_ms"] for c in batch.candles]), ("9-0", [180000, 240000])
        )
        await updates.aclose()
        redis.hgetall.return_value["instrument"] = "11"
        self.assertFalse((await feed.snapshot()).candles)

    async def test_cold_bucket_uses_raw_minutes_and_replaces_revisions(self):
        for timeframe, step in (("M5", 5), ("H1", 60), ("W1", 10080), ("MN1", 43200)):
            with self.subTest(timeframe=timeframe):
                feed, redis = self.feed(timeframe)
                start = bucket_start(1800000000000, step * 60000)
                minute_tail = self.snapshot(
                    "7-0", self.fields(start, 2), self.fields(start + 60000, 3)
                )

                async def tail(key):
                    return minute_tail if key.endswith(":M1") else {}

                redis.hgetall.side_effect = tail
                rows = [dict(timestamp_ms=start - 60000, open=1, high=1, low=1, close=1, volume=1)]
                with patch(
                    "db_accessor_client.live_candles.confirmed_candles",
                    new=AsyncMock(return_value=rows),
                ) as confirmed:
                    batch = await feed.snapshot()
                confirmed.assert_awaited_once_with(
                    "TEST", "M1", "FX", 7, start - step * 60000, start
                )
                self.assertEqual(
                    [b["timestamp_ms"] for b in batch.candles], [start - step * 60000, start]
                )
                self.assertEqual(batch.candles[-1]["volume"], 5)
                if feed.derived:
                    revised = feed._update_bucket(
                        dict(
                            batch.candles[-1], timestamp_ms=start + 60000, high=4, close=4, volume=4
                        )
                    )
                    self.assertEqual(
                        (revised["open"], revised["high"], revised["close"], revised["volume"]),
                        (2, 4, 4, 6),
                    )

    async def test_sparse_interior_minute_is_confirmed_before_m5_aggregation(self):
        feed, redis = self.feed("M5")
        start = bucket_start(1800000000000, 300000)
        tail = self.snapshot("7-0", self.fields(start), self.fields(start + 60000))
        redis.hgetall.side_effect = lambda key: tail if key.endswith(":M1") else {}
        full = [
            dict(
                timestamp_ms=start - i * 60000,
                open=1,
                high=100 if i == 3 else 1,
                low=1,
                close=1,
                volume=1,
            )
            for i in range(5, 0, -1)
        ]
        with (
            patch("db_accessor_client.chart_coverage.AsyncDatabaseAccessorClient") as storage,
            patch("db_accessor_client.chart_coverage.httpx.AsyncClient") as http,
        ):
            read = storage.return_value.__aenter__.return_value.get_candles
            read.side_effect = [pd.DataFrame(full[:2] + full[3:]), pd.DataFrame(full)]
            post = http.return_value.__aenter__.return_value.post
            post.return_value = Mock()
            post.return_value.json.return_value = dict(start_ms=start - 300000, end_ms=start)
            batch = await feed.snapshot()
        post.assert_awaited_once()
        self.assertEqual(read.await_count, 2)
        self.assertEqual((batch.candles[0]["high"], batch.candles[0]["volume"]), (100, 5))
