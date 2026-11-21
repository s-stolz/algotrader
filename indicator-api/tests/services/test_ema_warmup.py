import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pandas as pd
from app.schemas_live import LiveIndicatorStreamRequest
from app.services.candle_cache import CandleCache
from app.services.historical_indicator_service import run_historical_indicator
from app.services.live_indicator_manager import LiveIndicatorManager
from indicator_engine import run
from indicator_engine.indicators.ema import EMA

from tests.live_market_fixtures import live_market_resolver


class EmaWarmupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.params = {"window": 200, "source": "open"}
        self.prior_count = EMA.spec.plan_history(start_ms=0, params=self.params).predecessor_bars
        prices = np.r_[np.full(700, 65000.0), np.linspace(60000, 58000, 1300)]
        self.frame = pd.DataFrame(
            {field: prices for field in ("open", "high", "low", "close", "volume")},
            index=pd.date_range("2026-01-01", periods=len(prices), freq="1min", tz="UTC"),
        )
        self.frame["close"] += 20
        self.cache = CandleCache()
        self.market = dict(symbol="BTCUSD", exchange="BROKER", timeframe="M1")

    async def fetch(self, *, start_ms, end_ms, limit, **kwargs):
        frame = self.frame
        if start_ms is not None:
            frame = frame.loc[frame.index >= pd.Timestamp(start_ms, unit="ms", tz="UTC")]
        if end_ms is not None:
            frame = frame.loc[frame.index < pd.Timestamp(end_ms, unit="ms", tz="UTC")]
        return frame.tail(limit) if limit else frame

    async def history(self, start_ms, limit):
        with patch("app.services.historical_indicator_service.get_candles", side_effect=self.fetch):
            response = await run_historical_indicator(
                **self.market,
                indicator_id=6,
                custom_parameters=self.params,
                start_ms=start_ms,
                end_ms=None,
                limit=limit,
                candle_cache=self.cache,
            )
        return response["data"]["indicator_data"]

    async def test_range_after_market_closure_counts_available_predecessors(self):
        start = self.frame.index[-1] + pd.Timedelta(days=3)
        self.frame.loc[start] = self.frame.iloc[-1]
        points = await self.history(start.value // 1_000_000, 1)
        expected = run("ema", self.frame.tail(self.prior_count + 1), self.params)
        self.assertEqual([p["ema"] for p in points], [expected["ema"].iloc[-1]])

    async def test_short_history_still_displays_after_one_period(self):
        self.frame = self.frame.head(201)
        points = await self.history(None, 500)
        self.assertEqual(len(points), 2)

    async def test_live_cold_start_and_chart_handoff(self):
        for from_chart in (False, True):
            with self.subTest(from_chart=from_chart):
                await self.check_stream(from_chart)

    async def check_stream(self, from_chart):
        self.cache = CandleCache()
        if from_chart:
            points = await self.history(None, 500)
            baseline = self.frame.tail(self.prior_count + 500).copy()
            self.assertEqual(points[-1]["ema"], run("ema", baseline, self.params)["ema"].iloc[-1])
        else:
            baseline = self.frame.tail(self.prior_count + 1).copy()

        queue = asyncio.Queue()

        async def read(*args, **kwargs):
            return await queue.get()

        redis = Mock(xread=AsyncMock(side_effect=read), xadd=AsyncMock(), close=AsyncMock())
        manager = LiveIndicatorManager(self.cache, live_market_resolver("BTCUSD"))
        manager._redis = redis
        try:
            with patch(
                "app.services.live_indicator_manager.get_candles", side_effect=self.fetch
            ) as fetch:
                await manager.start_stream(
                    LiveIndicatorStreamRequest(
                        **self.market,
                        account_id="123",
                        market_id=1,
                        indicator_id=6,
                        parameters=self.params,
                    )
                )
                if from_chart:
                    fetch.assert_not_awaited()
                else:
                    assert fetch.await_args is not None
                    self.assertEqual(fetch.await_args.kwargs["limit"], self.prior_count + 1)
            final_time = baseline.index[-1]
            for i, offset in enumerate((0, 0, 1)):
                ts = final_time + pd.Timedelta(minutes=offset)
                price = 58100.0 + i
                baseline.loc[ts, "open"] = price
                timestamp_ms = ts.value // 1_000_000
                fields = dict(
                    t=str(timestamp_ms), o=str(price), c="58000", h="59000", l="57000", v="1"
                )
                await queue.put([("candles", [(str(i), fields)])])
                async with asyncio.timeout(2):
                    while redis.xadd.await_count <= i:
                        await asyncio.sleep(0)
                self.assertEqual(
                    json.loads(redis.xadd.await_args.args[1]["d"])["ema"],
                    run("ema", baseline, self.params)["ema"].iloc[-1],
                )
        finally:
            await manager.shutdown()
