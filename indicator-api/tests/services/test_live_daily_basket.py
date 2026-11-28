import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pandas as pd
from app import ENGINE_REGISTRY
from app.services.indicator_publication import IndicatorPublication
from app.services.live_daily_basket import LiveDailyBasket
from app.services.live_indicator_manager import LiveStreamSpec
from db_accessor_client.live_candles import CandleFeed
from indicator_engine.core.history import UTC_DAY_MS

from tests.live_market_fixtures import live_market_resolver


class DailyBasketTests(unittest.IsolatedAsyncioTestCase):
    def basket_for(self, timeframe):
        spec = LiveStreamSpec("123", "EURUSD", timeframe, 5, None, {}, market_id=1)
        assets = ENGINE_REGISTRY.get(spec.engine_id).spec.required_assets
        assert assets is not None
        markets = [
            dict(
                symbol=asset,
                broker_account_id=123,
                broker_environment="demo",
                broker_symbol_id=i,
                exchange="BROKER",
                symbol_id=i,
            )
            for i, asset in enumerate(assets, 1)
        ]
        return LiveDailyBasket(
            spec,
            [CandleFeed(self.redis, market, timeframe) for market in markets],
            IndicatorPublication(),
        )

    def setUp(self):
        self.redis = Mock(xadd=AsyncMock(), xrevrange=AsyncMock(return_value=[]))
        self.basket = self.basket_for("M1")
        self.frames = {
            asset: pd.DataFrame({"close": [1.0, 1.01, 1.02]}, index=[-60000, 0, 60000])
            for asset in self.basket.assets
        }
        self.fetch = patch(
            "app.services.anchored_indicator_service.get_candles", side_effect=self.get_candles
        )
        self.fetch.start()
        self.addCleanup(self.fetch.stop)
        self.storage = Mock(
            get_pending_recovery=AsyncMock(return_value=None),
            get_live_write_guard=AsyncMock(return_value=None),
        )
        client = patch("app.services.live_daily_history.AsyncDatabaseAccessorClient")
        client.start().return_value.__aenter__.return_value = self.storage
        self.addCleanup(client.stop)

    async def get_candles(self, *, symbol, start_ms, end_ms, limit, timeframe, **kwargs):
        from db_accessor_client import timeframe_to_minutes

        frame = self.frames[symbol]
        interval = timeframe_to_minutes(timeframe) * 60_000
        frame = frame.groupby(frame.index.to_numpy() // interval * interval).last()
        if start_ms is not None:
            frame = frame.loc[frame.index >= start_ms]
        if end_ms is not None:
            frame = frame.loc[frame.index < end_ms]
        if limit is not None:
            frame = frame.tail(limit)
        frame = frame.copy()
        frame.index = pd.to_datetime(frame.index, unit="ms", utc=True)
        return frame

    def ingest(self, timestamp, close=1.03, assets=None):
        for asset in assets or self.basket.assets:
            self.basket.ingest(asset, timestamp, close)

    async def start(self):
        self.ingest(120000)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)

    def output(self):
        return json.loads(self.redis.xadd.call_args.args[1]["d"])

    async def test_cold_source_snapshots_publish_complete_basket_before_partial_next_minute(self):
        markets = [source.market for source in self.basket.sources]

        async def tail(key):
            market = next(m for m in markets if f":{m['symbol']}:" in key)
            latest = 120000 if market == markets[-1] else 180000

            def encode(t):
                return json.dumps(dict(t=t, o=1.03, h=1.03, l=1.03, c=1.03, v=1))

            return dict(
                cursor="1-0",
                continuity="a",
                instrument=str(market["broker_symbol_id"]),
                environment="demo",
                previous=encode(latest - 60000),
                current=encode(latest),
            )

        self.redis.xrevrange.return_value = [("1-0", {})]
        self.redis.hgetall = AsyncMock(side_effect=tail)
        self.redis.xadd.side_effect = ["2-0", "3-0"]
        await self.basket.initialize()
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(
            [p["timestamp_ms"] for p in self.basket.publication.snapshot()["points"]],
            [60000, 120000],
        )
        self.assertEqual(
            {call.args[0] for call in self.storage.get_pending_recovery.await_args_list},
            {market["symbol_id"] for market in markets},
        )
        self.assertEqual([source.cursor for source in self.basket.sources], ["1-0"] * 7)

    async def test_midday_seed_and_intrabar_revision_match_historical_calculation(self):
        await self.start()
        first = self.output()
        self.ingest(120000, 1.05, [self.basket.assets[0]])
        await self.basket.publish(self.redis, 100)
        self.assertNotEqual(first, self.output())
        incremental = self.output()
        self.basket.needs_rebuild = True
        replay = self.basket.calculate()
        self.assertEqual(replay, [])
        np.testing.assert_allclose(
            list(incremental.values()), list(self.basket.published[120000].values())
        )
        self.assertEqual(len(self.output()), 8)

    async def test_next_candle_waits_for_all_pairs_and_never_carries_forward(self):
        await self.start()
        self.redis.xadd.reset_mock()
        self.ingest(180000, assets=self.basket.assets[:-1])
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()
        self.ingest(180000, 1.04, [self.basket.assets[-1]])
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_awaited_once()
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "180000")

    async def test_missing_history_pauses_until_recovered_without_restart(self):
        saved = self.frames[self.basket.assets[-1]].copy()
        self.frames[self.basket.assets[-1]] = saved.drop(0)
        self.ingest(120000)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()
        self.assertTrue(self.basket.needs_history)
        self.frames[self.basket.assets[-1]] = saved
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "120000")
        self.assertEqual(self.redis.xadd.call_args_list[0].args[1]["replay"], "1")

    async def test_gap_recovery_replays_missing_candles_and_corrects_daily_accumulation(self):
        await self.start()
        self.redis.xadd.reset_mock()
        self.ingest(300000, 1.06)
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()
        for frame in self.frames.values():
            frame.loc[120000] = 1.04
            frame.loc[180000] = 1.05
            frame.loc[240000] = 1.055
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(
            [call.args[1]["t"] for call in self.redis.xadd.call_args_list],
            ["120000", "180000", "240000", "300000"],
        )

    async def test_interruption_marker_waits_for_the_closed_candle_in_storage(self):
        await self.start()
        self.redis.xadd.reset_mock()
        source = self.basket.sources[0]
        self.redis.xrevrange.return_value = [("2-1", {})]
        self.redis.hgetall = AsyncMock(
            return_value=dict(
                instrument=str(source.market["broker_symbol_id"]),
                environment="demo",
                cursor="2-1",
                continuity="next",
                current=json.dumps(dict(t=180000, o=1.04, h=1.04, l=1.04, c=1.04, v=1)),
            )
        )
        await self.basket._consume(source, [("2-0", {"event": "interrupted"})])
        self.ingest(180000, 1.04, self.basket.assets[1:])
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()
        for frame in self.frames.values():
            frame.loc[120000] = 1.035
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "180000")

    async def test_older_correction_replays_prior_points_without_rewinding_live_tail(self):
        await self.start()
        self.ingest(180000, 1.04)
        await self.basket.publish(self.redis, 100)
        self.ingest(120000, 1.06, [self.basket.assets[0]])
        await self.basket.publish(self.redis, 100)
        correction = self.redis.xadd.call_args_list[-2].args[1]
        self.assertEqual(correction["t"], "120000")
        self.assertEqual(correction["replay"], "1")
        latest = self.redis.xadd.call_args.args[1]
        self.assertEqual(latest["t"], "180000")
        self.assertNotIn("replay", latest)

    async def test_midnight_reset_and_different_predecessor_times(self):
        await self.start()
        for i, frame in enumerate(self.frames.values()):
            frame.loc[UTC_DAY_MS - (i + 1) * 60000] = 1.03
        self.ingest(UTC_DAY_MS, 1.03)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        np.testing.assert_allclose(list(self.output().values()), 0.0)
        for rows in self.basket.live.values():
            self.assertEqual([t for t in rows if t < UTC_DAY_MS], [120000])

    async def test_live_manager_reads_all_sources_recovers_and_stops_on_last_reference(self):
        import asyncio

        from app.schemas_live import LiveIndicatorStreamRequest
        from app.services.candle_cache import CandleCache
        from app.services.live_indicator_manager import LiveIndicatorManager

        queue = asyncio.Queue()

        async def read(*args, **kwargs):
            try:
                result = await asyncio.wait_for(queue.get(), timeout=0.01)
            except TimeoutError:
                return []
            if isinstance(result, Exception):
                raise result
            return result

        self.redis.xread = AsyncMock(side_effect=read)
        self.redis.close = AsyncMock()
        resolver = live_market_resolver()
        resolver.dependencies.return_value = [source.market for source in self.basket.sources]
        self.redis.xrevrange.side_effect = lambda key, count: (
            [("0-1", {})] if key.startswith("candles:") else []
        )
        self.redis.hgetall = AsyncMock(
            side_effect=lambda key: next(
                dict(
                    cursor="0-1",
                    continuity="a",
                    instrument=str(source.market["broker_symbol_id"]),
                    environment="demo",
                )
                for source in self.basket.sources
                if key == f"chart-tail:{source.key}"
            )
        )
        self.redis.xrange = AsyncMock(return_value=[("0-1", {})])
        manager = LiveIndicatorManager(CandleCache(), resolver)
        manager._redis = self.redis
        request = LiveIndicatorStreamRequest(
            market_id=1,
            account_id="123",
            symbol="EURUSD",
            timeframe="M1",
            indicator_id=5,
        )
        try:
            started = await manager.start_stream(request)
            shared = await manager.start_stream(request)
            self.assertEqual(started.stream_id, shared.stream_id)
            self.assertEqual(shared.status, "already_running")
            session = next(iter(manager._sessions_by_key.values()))
            basket = session.daily_basket
            self.assertIsNotNone(basket)
            assert basket is not None

            def candle_rows(cursor, timestamp, price):
                fields = dict(t=timestamp, o=price, h=price, l=price, c=price, v=1)
                return [(source.key, [(cursor, fields)]) for source in basket.sources]

            await queue.put(candle_rows("1-0", 120000, 1.03))
            async with asyncio.timeout(3):
                while not self.redis.xadd.await_count:
                    await asyncio.sleep(0.01)
            self.assertEqual(
                set(self.redis.xread.call_args.args[0]), {source.key for source in basket.sources}
            )
            await queue.put(ConnectionError("redis disconnected"))
            async with asyncio.timeout(3):
                while not basket.awaiting_snapshot:
                    await asyncio.sleep(0.01)
            for frame in self.frames.values():
                frame.loc[120000] = 1.035
            basket.next_recovery = 0
            await queue.put(candle_rows("2-0", 180000, 1.04))
            async with asyncio.timeout(3):
                while self.redis.xadd.call_args.args[1]["t"] != "180000":
                    await asyncio.sleep(0.01)
            self.assertFalse((await manager.stop_stream(request)).stopped)
            assert session.task is not None
            self.assertFalse(session.task.done())
            self.assertTrue((await manager.stop_stream(request)).stopped)
            self.assertTrue(session.task.done())
            self.assertIsNone(await manager.get_status(started.stream_id))
        finally:
            await manager.shutdown()

    async def test_current_values_match_historical_api_for_same_complete_sources(self):
        from app.services.anchored_indicator_service import calculate_anchored_indicator

        await self.start()
        self.ingest(120000, 1.05, [self.basket.assets[0]])
        await self.basket.publish(self.redis, 100)
        for asset, frame in self.frames.items():
            frame.loc[120000] = self.basket.live[asset][120000]
        historical = await calculate_anchored_indicator(
            engine_id="currency_strength",
            parameters={},
            symbol="EURUSD",
            exchange=None,
            timeframe="M1",
            start_ms=120000,
            end_ms=180000,
            limit=None,
        )
        np.testing.assert_allclose(
            list(self.output().values()),
            historical.iloc[-1].to_numpy(dtype=float),
        )

    async def test_daily_timeframe_uses_previous_available_candle(self):
        self.basket = self.basket_for("D1")
        for index, asset in enumerate(self.basket.assets):
            self.frames[asset] = pd.DataFrame(
                {"close": [1.03]}, index=[-index * UTC_DAY_MS - 60000]
            )
        self.ingest(0, 1.03)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        np.testing.assert_allclose(list(self.output().values()), 0.0)

    async def test_same_candle_reconnect_recovers_its_authoritative_close_after_rollover(self):
        from app.services.anchored_indicator_service import calculate_anchored_indicator

        await self.start()
        self.basket.require_recovery()
        self.ingest(120000, 1.031)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        published = self.redis.xadd.await_count
        self.ingest(180000, 1.04)
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.await_count, published)

        self.ingest(120000, 1.034)
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.await_count, published)

        for frame in self.frames.values():
            frame.loc[120000] = 1.035
            frame.loc[180000] = 1.04
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "180000")
        historical = await calculate_anchored_indicator(
            engine_id="currency_strength",
            parameters={},
            symbol="EURUSD",
            exchange=None,
            timeframe="M1",
            start_ms=180000,
            end_ms=240000,
            limit=None,
        )
        np.testing.assert_allclose(list(self.output().values()), historical.iloc[-1].to_numpy())
        self.assertFalse(self.basket.needs_history)

    async def test_reconnect_protects_the_newest_inflight_candle_of_a_partial_basket(self):
        await self.start()
        self.ingest(180000, 1.04, [self.basket.assets[0]])
        self.basket.require_recovery()
        for frame in self.frames.values():
            frame.loc[120000] = 1.035
        self.ingest(180000, 1.04, self.basket.assets[1:])
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        published = self.redis.xadd.await_count
        self.ingest(240000, 1.05)
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.await_count, published)
        for frame in self.frames.values():
            frame.loc[180000] = 1.045
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "240000")

    async def test_midnight_waits_for_known_predecessors_to_reach_storage(self):
        from app.services.anchored_indicator_service import calculate_anchored_indicator

        times = np.arange(-60000, UTC_DAY_MS - 60000, 60000)
        for asset in self.basket.assets:
            self.frames[asset] = pd.DataFrame({"close": np.ones(len(times))}, index=times)
        prior = UTC_DAY_MS - 60000
        self.ingest(prior, 1.03)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        published = self.redis.xadd.await_count
        self.ingest(UTC_DAY_MS, 1.04)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.await_count, published)

        for frame in self.frames.values():
            frame.loc[prior] = 1.035
            frame.loc[UTC_DAY_MS] = 1.04
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], str(UTC_DAY_MS))
        historical = await calculate_anchored_indicator(
            engine_id="currency_strength",
            parameters={},
            symbol="EURUSD",
            exchange=None,
            timeframe="M1",
            start_ms=UTC_DAY_MS,
            end_ms=UTC_DAY_MS + 60000,
            limit=None,
        )
        np.testing.assert_allclose(list(self.output().values()), historical.iloc[-1].to_numpy())
        self.assertFalse(self.basket.needs_history)

    async def test_late_previous_day_source_prevents_an_older_predecessor_from_being_used(self):
        prior = UTC_DAY_MS - 60000
        for asset in self.basket.assets:
            self.frames[asset] = pd.DataFrame({"close": [1.0]}, index=[prior - 60000])
        self.ingest(prior, 1.03, self.basket.assets[:-1])
        self.ingest(UTC_DAY_MS, 1.04, self.basket.assets[:-1])
        await self.basket.recover()
        self.ingest(prior, 1.03, [self.basket.assets[-1]])
        self.ingest(UTC_DAY_MS, 1.04, [self.basket.assets[-1]])
        for asset in self.basket.assets[:-1]:
            self.frames[asset].loc[prior] = 1.03
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()

        self.frames[self.basket.assets[-1]].loc[prior] = 1.03
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_awaited_once()

    async def test_hourly_midnight_waits_for_final_minute_and_ignores_stale_aggregates(self):
        self.basket = self.basket_for("H1")
        prior = UTC_DAY_MS - 3_600_000
        for asset in self.basket.assets:
            self.frames[asset] = pd.DataFrame({"close": [1.0]}, index=[prior])
        self.ingest(prior, 1.03)
        self.ingest(UTC_DAY_MS, 1.04)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()

        for frame in self.frames.values():
            frame.loc[UTC_DAY_MS - 60000] = 1.03
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], str(UTC_DAY_MS))
        self.assertFalse(self.basket.needs_history)
        from app.services.anchored_indicator_service import calculate_anchored_indicator

        for frame in self.frames.values():
            frame.loc[UTC_DAY_MS] = 1.04
        historical = await calculate_anchored_indicator(
            engine_id="currency_strength",
            parameters={},
            symbol="EURUSD",
            exchange=None,
            timeframe="H1",
            start_ms=UTC_DAY_MS,
            end_ms=UTC_DAY_MS + 3_600_000,
            limit=None,
        )
        np.testing.assert_allclose(list(self.output().values()), historical.iloc[-1].to_numpy())
        # The seed must come from raw M1, even while a materialized H1 close is stale.
        self.assertAlmostEqual(float(self.basket.history[0].iloc[-1]["close"]), 1.03)

    async def test_hourly_reconnect_waits_for_interrupted_bucket_final_minute(self):
        hour = 3_600_000
        self.basket = self.basket_for("H1")
        for asset in self.basket.assets:
            self.frames[asset] = pd.DataFrame({"close": [1.0]}, index=[-60000])
        self.ingest(0, 1.03)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.basket.require_recovery()
        self.ingest(0, 1.035)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        count = self.redis.xadd.await_count
        for frame in self.frames.values():
            frame.loc[0] = 1.01
        self.ingest(hour, 1.04)
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertEqual(self.redis.xadd.await_count, count)
        for frame in self.frames.values():
            frame.loc[hour - 60000] = 1.035
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertFalse(self.basket.needs_history)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], str(hour))
        self.assertAlmostEqual(float(self.basket.history[0].loc[0, "close"]), 1.035)

    async def test_existing_closed_rows_wait_for_authoritative_backfill(self):
        await self.start()
        self.redis.xadd.reset_mock()
        self.basket.require_recovery()
        self.ingest(120000, 1.035)
        self.ingest(180000, 1.04)
        for frame in self.frames.values():
            frame.loc[120000] = 1.02
            frame.loc[180000] = 1.04
        self.storage.get_pending_recovery.return_value = {
            "next_ms": 120000,
            "target_ms": 179999,
        }
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.redis.xadd.assert_not_awaited()
        self.assertTrue(self.basket.needs_history)
        for frame in self.frames.values():
            frame.loc[120000] = 1.035
        self.storage.get_pending_recovery.return_value = None
        await self.basket.recover()
        await self.basket.publish(self.redis, 100)
        self.assertAlmostEqual(float(self.basket.history[0].loc[120000, "close"]), 1.035)
        self.assertEqual(self.redis.xadd.call_args.args[1]["t"], "180000")
