import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from app.domain.models import Trendbar
from app.domain.value_objects import AccountId, Timeframe
from app.infrastructure.redis_streams_publisher import RedisStreamsPublisher
from app.settings import Settings
from redis.asyncio import Redis


@unittest.skipUnless(os.getenv("RUN_CHART_REDIS_TESTS") == "1", "Opt in to isolated chart Redis")
class ChartPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_revision_flood_trim_and_source_change(self):
        server = shutil.which("redis-server")
        if not server:
            self.skipTest("redis-server is required")
        with tempfile.TemporaryDirectory(dir="/tmp") as temp:
            socket = str(Path(temp) / "redis.sock")
            process = subprocess.Popen(
                [server, "--port", "0", "--unixsocket", socket, "--save", "", "--appendonly", "no"],
                stdout=subprocess.DEVNULL,
            )
            redis = Redis(unix_socket_path=socket, decode_responses=True)
            try:
                for _ in range(100):
                    if Path(socket).exists():
                        break
                    await asyncio.sleep(0.01)
                publisher = RedisStreamsPublisher(
                    redis, replace(Settings(), candle_stream_maxlen=4), environment="demo"
                )
                key = "candles:123:BTCUSD:M1"
                bar = Trendbar(
                    *(Decimal(20) for _ in range(4)),
                    v=1,
                    t=60000,
                )

                async def publish(ts, instrument=10, session="one", **kw):
                    await publisher.publish_candle(
                        AccountId(123),
                        "BTCUSD",
                        Timeframe.M1,
                        instrument,
                        session,
                        replace(bar, t=ts, **kw),
                    )

                await publish(60000)
                for i in range(220):
                    await publish(120000, v=i)
                state = await redis.hgetall("chart-tail:" + key)
                self.assertEqual(json.loads(state["previous"])["t"], "60000")
                self.assertEqual(json.loads(state["current"])["v"], "219")
                entries = await redis.xrevrange(key, count=1)
                assert entries and entries[0]
                latest = entries[0][0]
                assert isinstance(latest, str)
                self.assertEqual(state["cursor"], latest)
                await publish(180000)
                following = await redis.xrange(key, min="(" + latest)
                assert following and following[0]
                assert isinstance(following[0][1], dict)
                self.assertEqual(set(following[0][1]), set("ohlcvt"))
                await publish(180000, session="two", instrument=15)
                state = await redis.hgetall("chart-tail:" + key)
                last_id = following[0][0]
                assert isinstance(last_id, str)
                following = await redis.xrange(key, min="(" + last_id)
                assert following
                self.assertEqual(following[0], (state["boundary"], {"event": "interrupted"}))
                self.assertEqual((state["previous"], state["instrument"]), ("", "15"))
                await publish(240000, session="two", instrument=15)
                await publish(180000, session="two", instrument=15, v=99)
                state = await redis.hgetall("chart-tail:" + key)
                self.assertEqual(json.loads(state["previous"])["v"], "99")
                self.assertEqual(json.loads(state["current"])["t"], "240000")
                for t in (300000, 60000, 240000, 180000):
                    await publish(t, session="late")
                    state = await redis.hgetall("chart-tail:" + key)
                    self.assertEqual(json.loads(state["current"])["t"], "300000")
                    if t != 300000:
                        expected = "60000" if t == 60000 else "240000"
                        self.assertEqual(json.loads(state["previous"])["t"], expected)
                await redis.delete(key)
                await publish(360000, session="late")
                recreated = await redis.xrange(key)
                assert recreated
                self.assertEqual(recreated[0][1], {"event": "interrupted"})
                state = await redis.hgetall("chart-tail:" + key)
                self.assertEqual(state["previous"], "")
                self.assertEqual(state["boundary"], recreated[0][0])
                await redis.xtrim(key, maxlen=0, approximate=False)
                await publish(420000, session="late")
                resumed = await redis.xrange(key)
                assert resumed
                self.assertEqual(len(resumed), 1)
                state = await redis.hgetall("chart-tail:" + key)
                self.assertEqual(json.loads(state["previous"])["t"], "360000")
            finally:
                await redis.aclose()
                process.terminate()
                process.wait(timeout=5)
