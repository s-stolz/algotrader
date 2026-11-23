import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from app.chart_fanout import ChartFanout
from db_accessor_client.live_candles import ChartPointBatch


class Feed:
    def __init__(self):
        self.ready = asyncio.Event()
        self.rows = asyncio.Queue()
        self.starts = 0

    async def snapshot(self):
        self.starts += 1
        await self.ready.wait()
        return ChartPointBatch([{"timestamp_ms": 60}, {"timestamp_ms": 120}], True, "2-0")

    async def changes(self, *, count, block):
        while True:
            yield await self.rows.get()


class ChartFanoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_and_late_subscribers_share_ordered_reader(self):
        feed = Feed()
        channel = ChartFanout(feed, "indicator", {"market_id": 1})
        first, late = AsyncMock(), AsyncMock()
        try:
            channel.join(1, first, {"generation": "a", "clientIndicatorId": "manual"})
            feed.ready.set()
            await feed.rows.put(ChartPointBatch([{"timestamp_ms": 180}], False, "3-0"))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            channel.join(1, late, {"generation": "b", "clientIndicatorId": "run"})
            await feed.rows.put(ChartPointBatch([{"timestamp_ms": 240}], False, "4-0"))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            initial = [json.loads(call.args[0]) for call in first.send.await_args_list]
            joined = [json.loads(call.args[0]) for call in late.send.await_args_list]
            self.assertEqual(feed.starts, 1)
            self.assertEqual(
                [m["type"] for m in initial],
                ["indicatorSnapshot", "indicatorUpdate", "indicatorUpdate"],
            )
            self.assertEqual([p["timestamp_ms"] for p in joined[0]["points"]], [120, 180])
            self.assertEqual(
                (joined[0]["cursor"], joined[1]["timestamp_ms"], joined[1]["generation"]),
                ("3-0", 240, "b"),
            )
            channel.leave(1, "manual")
            self.assertTrue(channel.has_client(1))
        finally:
            channel.close()
            await asyncio.sleep(0)

    async def test_repeated_overflow_preserves_the_range_of_discarded_corrections(self):
        channel = ChartFanout(Feed(), "indicator", {})
        receiver = AsyncMock()
        channel.join(1, receiver, {"generation": "join"})
        try:

            def publish(t, revision, replay=False):
                point = dict(timestamp_ms=t, values={"EUR": revision}, replay=replay)
                channel.publish(ChartPointBatch([point], False, f"{revision}-0"))

            publish(120000, 1)
            publish(180000, 2)
            publish(60000, 3, replay=True)
            for i in range(4, 1029):
                publish(180000, i)
            publish(120000, 1029, replay=True)
            for i in range(1030, 1543):
                publish(180000, i)
            await asyncio.sleep(0)
            snapshot = json.loads(receiver.send.await_args_list[0].args[0])
            self.assertEqual(snapshot["replayRange"], [60000, 120000])
            self.assertEqual([p["timestamp_ms"] for p in snapshot["points"]], [120000, 180000])
        finally:
            channel.close()
            await asyncio.sleep(0)
