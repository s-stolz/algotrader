"""Run in the live trading environment with an isolated Redis Unix socket."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]


def history_directory(timestamps):
    directory = AsyncMock(database_url="http://db")
    candles = [dict(timestamp_ms=t, open=1, high=1, low=1, close=1, volume=1) for t in timestamps]

    def request(method, url, **kwargs):
        if url.startswith("http://db/recoveries/live-writes/"):
            return {"guard": None}
        if url.startswith("http://db/recoveries/"):
            return {"pending": None}
        if url.startswith("http://db/candles/"):
            return candles
        raise AssertionError(f"Unexpected request: {method} {url}")

    directory.request.side_effect = request
    return directory


@unittest.skipUnless(os.getenv("RUN_CHART_REDIS_TESTS") == "1", "Opt in to chart Redis")
class CandleDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missed_revisions_and_session_change_during_formation(self):
        server = shutil.which("redis-server")
        if not server:
            self.skipTest("redis-server required")
        with tempfile.TemporaryDirectory(dir="/tmp") as temp:
            path = str(Path(temp) / "bot.sock")
            process = subprocess.Popen(
                [server, "--port", "0", "--unixsocket", path, "--save", "", "--appendonly", "no"],
                stdout=subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(10):
                    while not Path(path).exists():
                        await asyncio.sleep(0.01)
                    await self.exercise(path)
            finally:
                process.terminate()
                process.wait(timeout=5)

    async def exercise(self, path):
        modules = ["live-trading-service/src", "broker-service"]
        with patch.object(sys, "path", [str(ROOT / d) for d in modules] + sys.path):
            from app.domain.models import Trendbar
            from app.domain.value_objects import AccountId, Timeframe
            from app.infrastructure.redis_streams_publisher import RedisStreamsPublisher
            from app.settings import Settings
            from live_trading.accounts.workspace import ContinuityError
            from live_trading.bots.candle_feed import MINUTE, CandleFeed
            from redis.asyncio import Redis
            from strategies.examples.sma_crossover import build_sma_crossover_strategy

        redis = Redis(unix_socket_path=path, decode_responses=True, protocol=2)
        self.addAsyncCleanup(redis.aclose)
        publisher = RedisStreamsPublisher(
            redis, Settings(candle_stream_maxlen=4), environment="demo"
        )
        key = "candles:42:BTCUSD:M1"
        start = 1728000000000

        async def publish(i, session="one"):
            await publisher.publish_candle(
                AccountId(42),
                "BTCUSD",
                Timeframe.M1,
                7,
                session,
                Trendbar(
                    *(Decimal("91234.56789") for _ in range(4)), v=123456, t=start + i * MINUTE
                ),
            )

        directory = history_directory(start + i * MINUTE for i in range(-10, 5))
        bot = dict(
            instrument_id="7",
            configuration=dict(
                symbol="BTCUSD", timeframe="M5", execution=dict(allowed_directions="long_only")
            ),
        )
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            bot,
            9,
            build_sma_crossover_strategy(fast_window=1, slow_window=2),
        )
        await publish(1)
        await feed.capture_tail()
        for _ in range(220):
            await publish(2)
        self.assertLess(await redis.xlen(key), 220)
        _, fields = (await redis.xrevrange(key, count=1))[0]
        self.assertEqual(set(fields), set("ohlcvt"))
        self.assertLessEqual(len(json.dumps(fields, separators=(",", ":")).encode()), 128)
        with self.assertRaises(ContinuityError):
            await anext(feed.follow())
        await feed.capture_tail()
        await publish(3, "two")
        self.assertEqual((await redis.xrevrange(key, count=2))[1][1], {"event": "interrupted"})
        with self.assertRaises(ContinuityError):
            await anext(feed.follow())
        await feed.capture_tail()
        await publish(4, "two")
        await publish(5, "two")
        decision = await anext(feed.follow())
        self.assertEqual(decision.boundary_ms, start + 5 * MINUTE)

        with patch.object(sys, "path", [str(ROOT / d) for d in modules] + sys.path):
            for sequence in (0, 1):
                for split in (True, False):
                    with self.subTest(sequence=sequence, split=split):
                        await self.check_correction(redis, sequence, split)

    async def check_correction(self, redis, sequence, split):
        from domain.orders import OrderAction, OrderCommand
        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from live_trading.bots.candle_feed import MINUTE, CandleFeed
        from strategies.base import IndicatorFeatureRequirement
        from strategies.examples.sma_crossover import build_sma_crossover_strategy
        from strategies.orders import OrderStrategyModel

        observed = {}

        def evaluate(boundary, previous, current):
            observed[boundary] = current["strength"]
            if current["strength"] > 0:
                return [OrderCommand(boundary, OrderAction.CANCEL, "old")]
            return []

        strategy = build_sma_crossover_strategy()
        strategy.indicator_requirements = (
            IndicatorFeatureRequirement("strength", "currency_strength", "EUR", output_asset="FX"),
        )
        strategy.feature_specs = ("strength",)
        strategy.order_model = OrderStrategyModel(lambda *_: [], evaluate)
        inputs = {
            asset: dict(market_id=i, instrument_id=str(i), timeframe="M10")
            for i, asset in enumerate(CurrencyStrength.spec.required_assets or [], 10)
        }
        config = dict(
            symbol="BTCUSD",
            timeframe="M1",
            inputs=inputs,
            execution=dict(allowed_directions="long_only"),
        )
        directory = history_directory(i * MINUTE for i in range(1420, 1450))
        account = dict(environment="demo", accountId=f"9{sequence}{int(split)}")
        feed = CandleFeed(
            directory, redis, account, dict(configuration=config, instrument_id="7"), 9, strategy
        )

        def minute(i, price=1):
            return dict(t=str(i * MINUTE), o=price, h=price, l=price, c=price, v=1)

        for symbol in ["BTCUSD", *inputs]:
            key = f"candles:{account['accountId']}:{symbol}:M1"
            cursor = await redis.xadd(key, minute(1450), id="900-0")
            await redis.hset(
                "chart-tail:" + key,
                mapping=dict(
                    continuity="one",
                    instrument=inputs.get(symbol, {}).get("instrument_id", "7"),
                    environment="demo",
                    cursor=cursor,
                    current=json.dumps(minute(1450)),
                    previous=json.dumps(minute(1449)),
                ),
            )

        primary = f"candles:{account['accountId']}:BTCUSD:M1"
        secondary = f"candles:{account['accountId']}:EURUSD:M1"
        await redis.xadd(primary, minute(1450), id="1000-0")
        await redis.xadd(primary, minute(1451), id="1000-1")
        decisions = feed.follow()
        if split:
            first = await anext(decisions)
        await redis.xadd(secondary, minute(1449, 2), id=f"1000-{sequence}")
        await redis.xadd(primary, minute(1452), id="1001-0")
        if not split:
            first = await anext(decisions)
        self.assertEqual(observed[1451 * MINUTE], 0)
        self.assertEqual(first.commands, ())
        second = await anext(decisions)
        self.assertGreater(observed[1452 * MINUTE], 0)
        self.assertEqual(len(second.commands), 1)
        await decisions.aclose()
