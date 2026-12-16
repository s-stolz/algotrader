import json
import unittest
from unittest.mock import AsyncMock

import pandas as pd
from live_trading.bots.candle_feed import MINUTE, CandleFeed
from live_trading.execution.executions import revision
from strategy_engine.evaluation import OrderDecision, TargetDecision
from strategy_engine.indicators import build_feature_frame
from strategy_engine.order_bars import close_timestamps, feature_matrix


def minute(index, price):
    return dict(t=str(index * MINUTE), o=price, h=price, l=price, c=price, v=1)


def tail(index, instrument="7"):
    return dict(
        current=json.dumps(minute(index, index)),
        previous=json.dumps(minute(index - 1, index - 1)),
        continuity="one",
        cursor="1-0",
        instrument=instrument,
        environment="demo",
    )


def history(start, end):
    return [
        dict(timestamp_ms=i * MINUTE, open=i, high=i, low=i, close=i, volume=1)
        for i in range(start, end)
    ]


class CandleFeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_close_after_market_closures_matches_batch(self):
        for timeframe, buckets, slow in [
            ("M1", [1438, 1439, 5760], 2),
            ("D1", [day for day in range(1, 31) if day % 7 in range(1, 6)], 21),
        ]:
            with self.subTest(timeframe=timeframe):
                minutes = 1 if timeframe == "M1" else 1440
                starts = [day * minutes for day in buckets]
                prices = [4] * (len(starts) - 2) + [1, 4]
                candles = [
                    dict(timestamp_ms=t * MINUTE, open=p, high=p, low=p, close=p, volume=1)
                    for start, p in zip(starts, prices, strict=True)
                    for t in range(start, start + minutes)
                ]
                boundary = starts[-1] + minutes
                feed = self.sma_feed(candles, timeframe, slow, boundary)
                frame = pd.DataFrame(candles[::minutes]).assign(symbol="EURUSD", volume=minutes)
                features = build_feature_frame(
                    bars=frame, strategy=feed.strategy, timeframe=timeframe
                )
                batch = feed.strategy.decision_model(feature_matrix(features, "EURUSD"))
                expected = batch.signals_by_symbol["EURUSD"][-1]
                self.assertEqual(expected, 1)
                decision = await anext(feed.follow())
                assert isinstance(decision, TargetDecision)
                self.assertEqual(decision.signal, expected)
                self.assertEqual(decision.boundary_ms, boundary * MINUTE)
                self.assertFalse(feed.waiting)

    def sma_feed(self, candles, timeframe, slow, boundary, pending=None, guard=None):
        from strategies.examples.sma_crossover import build_sma_crossover_strategy

        def request(method, url, params):
            if "/recoveries/" in url:
                self.assertEqual(params, dict(account_id="42"))
                if url.endswith("/live-writes/9"):
                    return dict(guard=guard)
                self.assertTrue(url.endswith("/recoveries/9"))
                return dict(pending=pending)
            self.assertEqual(params["market_id"], 9)
            self.assertEqual(params["timeframe"], "M1")
            rows = [
                row
                for row in candles
                if params.get("start_ms", 0) <= row["timestamp_ms"] < params["end_ms"]
            ]
            return rows[-params.get("limit", len(candles)) :]

        redis = AsyncMock()
        redis.hgetall.return_value = dict(
            tail(boundary - 1),
            previous=json.dumps(
                minute(candles[-2]["timestamp_ms"] // MINUTE, candles[-2]["close"])
            ),
            current=json.dumps(minute(boundary - 1, candles[-1]["close"])),
        )
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.side_effect = [[("candles:42:EURUSD:M1", [("2-0", minute(boundary, 9999))])]]
        directory = AsyncMock(database_url="http://db")
        directory.request.side_effect = request
        config = dict(
            symbol="EURUSD", timeframe=timeframe, execution=dict(allowed_directions="long_only")
        )
        return CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            build_sma_crossover_strategy(fast_window=1, slow_window=slow),
        )

    async def test_unconfirmed_gap_cannot_seed_a_crossover(self):
        from live_trading.accounts.workspace import ContinuityError

        candles = [
            dict(timestamp_ms=t * MINUTE, open=p, high=p, low=p, close=p, volume=1)
            for t, p in [(1438, 4), (1439, 1), (5760, 4)]
        ]
        for state in [
            dict(pending=dict(next_ms=1440 * MINUTE, target_ms=5760 * MINUTE - 1)),
            dict(guard=dict(boundary_ms=1439 * MINUTE)),
        ]:
            with self.subTest(state=state):
                feed = self.sma_feed(candles, "M1", 2, 5761, **state)
                with self.assertRaises(ContinuityError):
                    await anext(feed.follow())

    async def test_late_revision_only_changes_subsequent_decisions_across_read_sizes(self):
        from strategies.examples.sma_crossover import build_sma_crossover_strategy

        key = "candles:42:BTCUSD:M1"
        events = [("2-0", minute(11, 5)), ("3-0", minute(10, 0.5)), ("4-0", minute(12, 6))]
        config = dict(
            symbol="BTCUSD", timeframe="M1", execution=dict(allowed_directions="long_only")
        )
        for batches in [[events[:1], events[1:]], [events]]:
            with self.subTest(batches=batches):
                redis = AsyncMock()
                redis.hgetall.return_value = dict(
                    tail(10), previous=json.dumps(minute(9, 1)), current=json.dumps(minute(10, 4))
                )
                redis.xrange.return_value = [("1-0", {})]
                redis.xread.side_effect = [[(key, batch)] for batch in batches]
                directory = AsyncMock(database_url="http://db")
                directory.request.return_value = history(6, 10)
                feed = CandleFeed(
                    directory,
                    redis,
                    dict(environment="demo", accountId="42"),
                    dict(configuration=config, instrument_id="7"),
                    9,
                    build_sma_crossover_strategy(fast_window=1, slow_window=2),
                )
                decisions = feed.follow()
                for index in (11, 12):
                    decision = await anext(decisions)
                    assert isinstance(decision, TargetDecision)
                    self.assertEqual(decision.boundary_ms, index * MINUTE)
                    self.assertEqual(decision.target_quantity, 1)

    async def test_opening_range_matches_replay_at_session_close(self):
        redis = AsyncMock()
        redis.hgetall.return_value = tail(509)
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.return_value = [("candles:42:BTCUSD:M1", [("2-0", minute(510, 9999))])]
        directory = AsyncMock(database_url="http://db")
        directory.request.return_value = history(480, 509)
        config = dict(
            symbol="BTCUSD",
            timeframe="M5",
            strategy_id="opening_range_breakout",
            strategy_version=2,
            parameters=dict(start_time="08:00", end_time="08:30", close_time="15:00"),
            execution=dict(allowed_directions="long_and_short"),
        )
        strategy = revision(config)
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            strategy,
        )
        bars = pd.DataFrame(
            [
                dict(
                    timestamp_ms=i * MINUTE,
                    symbol="BTCUSD",
                    open=i,
                    high=i + 4,
                    low=i,
                    close=i + 4,
                    volume=5,
                )
                for i in range(480, 510, 5)
            ]
        )
        features = build_feature_frame(strategy=strategy, bars=bars, timeframe="M5")
        assert strategy.order_model is not None
        commands = strategy.order_model.build_commands(
            feature_matrix(features, "BTCUSD"), close_timestamps(bars, "M5")
        )
        self.assertEqual(len(commands), 2)
        expected = OrderDecision(510 * MINUTE, tuple(commands))
        self.assertEqual(await anext(feed.follow()), expected)
        self.assertFalse(feed.waiting)

        directory.request.side_effect = lambda method, url, **kwargs: (
            dict(guard=None, pending=None)
            if "/recoveries/" in url
            else directory.request.return_value
        )
        for missing in (range(490, 495), [492]):
            with self.subTest(missing=missing):
                directory.request.return_value = [
                    r for r in history(480, 509) if r["timestamp_ms"] // MINUTE not in missing
                ]
                self.assertEqual(await anext(feed.follow()), OrderDecision(510 * MINUTE, ()))
        invalid = history(480, 509)
        invalid[12].update(high=1, low=999)
        directory.request.return_value = invalid
        self.assertEqual(await anext(feed.follow()), OrderDecision(510 * MINUTE, ()))

        # A rejoin sees a complete suffix while ingestion is repairing the first M5.
        redis.hgetall.return_value = tail(504)
        key = "candles:42:BTCUSD:M1"
        redis.xread.side_effect = [
            [(key, [("2-0", minute(505, 505))])],
            [(key, [(f"{i}-0", minute(i, i)) for i in range(506, 511)])],
        ]
        directory.request.return_value = history(485, 504)
        decisions = feed.follow()
        self.assertEqual(await anext(decisions), OrderDecision(505 * MINUTE, ()))
        self.assertEqual(feed.waiting, "BTCUSD")
        directory.request.return_value = history(480, 510)
        self.assertEqual(await anext(decisions), expected)
        self.assertFalse(feed.waiting)

    async def test_daily_basket_uses_last_available_seed_across_market_closure(self):
        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from strategies.base import IndicatorFeatureRequirement
        from strategies.examples.sma_crossover import build_sma_crossover_strategy
        from strategies.orders import OrderStrategyModel

        observed = {}

        def evaluate(boundary, previous, current):
            observed[boundary] = current
            return []

        strategy = build_sma_crossover_strategy()
        strategy.metadata = {}
        strategy.indicator_requirements = (
            IndicatorFeatureRequirement("strength", "currency_strength", "EUR", output_asset="FX"),
        )
        strategy.feature_specs = ("strength",)
        strategy.order_model = OrderStrategyModel(lambda *_: [], evaluate)
        sources = {
            asset: dict(market_id=i, instrument_id=str(i), timeframe="M10")
            for i, asset in enumerate(CurrencyStrength.spec.required_assets or [], 10)
        }
        config = dict(
            symbol="BTCUSD",
            timeframe="M5",
            inputs=sources,
            execution=dict(allowed_directions="long_only"),
        )
        redis = AsyncMock()
        redis.hgetall.side_effect = lambda name: tail(
            5769 if "BTCUSD" in name else 5770,
            str(sources.get(name.split(":")[3], {}).get("instrument_id", "7")),
        )
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.side_effect = [[("candles:42:BTCUSD:M1", [("2-0", minute(5770, 9999))])]]

        def request(method, url, params):
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            rows = (
                history(5755, 5770)
                if url.endswith("/BTCUSD")
                else (history(1430, 1440) + history(5760, 5770))
            )
            return [
                row for row in rows if params["start_ms"] <= row["timestamp_ms"] < params["end_ms"]
            ]

        directory = AsyncMock(database_url="http://db")
        directory.request.side_effect = request
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            strategy,
        )
        decision = await anext(feed.follow())
        bars = pd.DataFrame(history(5755, 5770)[::5]).assign(symbol="BTCUSD")
        reference = pd.DataFrame(
            [
                dict(timestamp_ms=i * MINUTE, close=p)
                for i, p in [(1435, 1439), (5760, 1439), (5765, 5769)]
            ]
        )
        batch = build_feature_frame(
            bars=bars,
            strategy=strategy,
            timeframe="M5",
            feature_bars={asset: reference.assign(symbol=asset) for asset in sources},
        )
        self.assertFalse(feed.waiting)
        self.assertAlmostEqual(observed[decision.boundary_ms]["strength"], batch.strength.iloc[-1])
        self.assertEqual(observed[decision.boundary_ms]["indicators_available"], 1)

    async def test_rebuild_basket_waits_for_inputs_and_uses_only_completed_source_closes(self):
        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from live_trading.accounts.workspace import ContinuityError
        from live_trading.execution.demo_execution import DemoExecution
        from strategies.base import (
            BarStrategyModel,
            IndicatorFeatureRequirement,
            StrategyDefinition,
        )
        from strategies.conditions import ConditionRule

        model = BarStrategyModel(
            (ConditionRule.above("strength", 0),), (ConditionRule.below("strength", 0),)
        )
        strategy = StrategyDefinition(
            "basket",
            ("strength",),
            model.build_signals,
            model.build_positions,
            (
                IndicatorFeatureRequirement(
                    "strength", "currency_strength", "EUR", output_asset="FX"
                ),
            ),
            model,
        )
        sources = {
            asset: dict(market_id=i, instrument_id=str(i), timeframe="M10")
            for i, asset in enumerate(CurrencyStrength.spec.required_assets or [], 10)
        }
        config = dict(
            symbol="BTCUSD",
            timeframe="M5",
            inputs=sources,
            execution=dict(allowed_directions="long_only"),
        )
        bot = dict(configuration=config, instrument_id="7")
        redis = AsyncMock()
        tails = {
            asset: tail(5790, str(source["instrument_id"])) for asset, source in sources.items()
        }
        tails["BTCUSD"] = tail(5775)
        redis.hgetall.side_effect = lambda name: tails.get(name.split(":")[3], {})
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.side_effect = [
            [("candles:42:BTCUSD:M1", [(f"{i}-0", minute(i, i)) for i in range(5776, 5781)])]
        ]

        def request(method, url, params):
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            asset = url.split("/")[-1]
            if asset == "BTCUSD":
                return history(4315, 5775)
            self.assertEqual(params["market_id"], sources[asset]["market_id"])
            # Friday's last close seeds Monday. EUR falls at 5770 and rebounds at 5780.
            rows = history(1430, 1440) + history(5760, 5790)
            for row in rows:
                price = 100
                if asset == "EURUSD" and row["timestamp_ms"] >= 5760 * MINUTE:
                    price = 90 if row["timestamp_ms"] < 5770 * MINUTE else 110
                row.update(open=price, high=price, low=price, close=price)
            return rows

        directory = AsyncMock(database_url="http://db")
        directory.request.side_effect = request
        feed = CandleFeed(
            directory, redis, dict(environment="demo", accountId="42"), bot, 9, strategy
        )
        eur = tails.pop("EURUSD")
        with self.assertRaises(ContinuityError):
            await feed.rebuild_target(5755 * MINUTE)
        tails["EURUSD"] = eur
        boundary, decisions = await feed.rebuild_target(5755 * MINUTE)
        self.assertEqual(boundary, 5775 * MINUTE)
        self.assertEqual(
            [(d.boundary_ms, d.target_quantity) for d in decisions],
            [(5770 * MINUTE, 0), (5775 * MINUTE, 0)],
        )
        demo = DemoExecution(directory, bot, "42", AsyncMock())
        demo.recover_targets(boundary, decisions)
        self.assertEqual(demo.reductions["BUY"], (boundary, None))
        self.assertIsNone(demo.signal)
        fresh = await anext(feed.follow())
        assert isinstance(fresh, TargetDecision)
        self.assertEqual((fresh.boundary_ms, fresh.target_quantity), (5780 * MINUTE, 1))

    async def test_follow_confirms_next_input_close_after_successful_replay(self):
        from strategies.base import BarStrategyModel
        from strategies.conditions import ConditionRule

        directory = AsyncMock(database_url="http://db")
        redis = AsyncMock()
        model = BarStrategyModel(
            (ConditionRule.above("strength", 0),), (ConditionRule.below("strength", 0),)
        )
        feed, sources = self.daily_basket(directory, redis, model)
        tails = {
            asset: tail(1451, str(source["instrument_id"])) for asset, source in sources.items()
        }
        tails["BTCUSD"] = tail(1445)
        redis.hgetall.side_effect = lambda name: tails[name.split(":")[3]]
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.side_effect = [
            [("candles:42:BTCUSD:M1", [(f"{i}-0", minute(i, i)) for i in range(1446, 1456)])]
        ]
        pending = dict(next_ms=1441 * MINUTE, target_ms=1449 * MINUTE)

        def request(method, url, params):
            if url.endswith(f"/recoveries/{sources['EURUSD']['market_id']}"):
                return dict(pending=pending)
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            rows = history(1420, params["end_ms"] // MINUTE)
            if not url.endswith("/BTCUSD"):
                for row in rows:
                    price = 100
                    if url.endswith("/EURUSD") and row["timestamp_ms"] == 1449 * MINUTE:
                        price = 110 if pending else 90
                    row.update(open=price, close=price, high=price, low=price)
            return rows

        directory.request.side_effect = request
        self.assertEqual(await feed.rebuild_target(1440 * MINUTE), (1445 * MINUTE, []))
        follow = feed.follow()
        held = await anext(follow)
        assert isinstance(held, TargetDecision)
        self.assertIsNone(held.target_quantity)
        self.assertEqual(feed.waiting, "EURUSD")
        pending = None
        corrected = await anext(follow)
        assert isinstance(corrected, TargetDecision)
        self.assertEqual((corrected.boundary_ms, corrected.target_quantity), (1455 * MINUTE, 0))
        self.assertFalse(feed.waiting)

    async def test_recovery_keeps_independent_exit_while_fx_is_late(self):
        from live_trading.execution.demo_execution import DemoExecution

        directory = AsyncMock(database_url="http://db")
        redis = AsyncMock()
        feed, sources = self.daily_basket(directory, redis)
        tails = {
            asset: tail(1448 if asset == "EURUSD" else 1460, str(source["instrument_id"]))
            for asset, source in sources.items()
        }
        tails["BTCUSD"] = dict(tail(1455), previous=json.dumps(minute(1454, 1000)))
        redis.hgetall.side_effect = lambda name: tails[name.split(":")[3]]
        redis.xrange.return_value = [("1-0", {})]

        pending = dict(next_ms=1441 * MINUTE, target_ms=1449 * MINUTE)

        def request(method, url, params):
            if url.endswith(f"/recoveries/{sources['EURUSD']['market_id']}"):
                return dict(pending=pending)
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            return history(1420, params["end_ms"] // MINUTE)

        directory.request.side_effect = request
        boundary, decisions = await feed.rebuild_target(1445 * MINUTE)
        self.assertEqual(boundary, 1455 * MINUTE)
        self.assertEqual([(d.boundary_ms, d.target_quantity) for d in decisions], [(boundary, 0)])
        bot = dict(instrument_id="7", configuration=dict(execution={}))
        demo = DemoExecution(directory, bot, "42", AsyncMock())
        demo.recover_targets(boundary, decisions)
        self.assertEqual(demo.reductions["BUY"], (boundary, None))
        self.assertIsNone(demo.signal)

        tails["EURUSD"] = tail(1460, str(sources["EURUSD"]["instrument_id"]))
        self.assertEqual(await feed.rebuild_target(boundary), (boundary, []))
        redis.xread.side_effect = [
            [("candles:42:BTCUSD:M1", [(f"{i}-0", minute(i, i)) for i in range(1456, 1466)])]
        ]
        follow = feed.follow()
        held = await anext(follow)
        assert isinstance(held, TargetDecision)
        self.assertIsNone(held.target_quantity)
        self.assertIn("EURUSD", feed.waiting)
        pending = None
        fresh = await anext(follow)
        assert isinstance(fresh, TargetDecision)
        self.assertEqual((fresh.boundary_ms, fresh.target_quantity), (1465 * MINUTE, 1))

    def daily_basket(self, directory, redis, model=None):
        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from strategies.base import (
            BarStrategyModel,
            IndicatorFeatureRequirement,
            StrategyDefinition,
        )
        from strategies.conditions import ConditionRule

        model = model or BarStrategyModel(
            (ConditionRule.above("close", "open"),), (ConditionRule.below("close", "open"),)
        )
        strategy = StrategyDefinition(
            "basket",
            ("strength",),
            model.build_signals,
            model.build_positions,
            (
                IndicatorFeatureRequirement(
                    "strength", "currency_strength", "EUR", output_asset="FX"
                ),
            ),
            model,
        )
        sources = {
            asset: dict(market_id=i, instrument_id=str(i), timeframe="M10")
            for i, asset in enumerate(CurrencyStrength.spec.required_assets or [], 10)
        }
        config = dict(
            symbol="BTCUSD",
            timeframe="M5",
            inputs=sources,
            execution=dict(allowed_directions="long_only"),
        )
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            strategy,
        )
        return feed, sources

    async def test_daily_basket_holds_entries_on_late_input_but_keeps_exits(self):
        directory = AsyncMock(database_url="http://db")
        redis = AsyncMock()
        feed, sources = self.daily_basket(directory, redis)
        key = "candles:42:BTCUSD:M1"

        def snapshot(name):
            asset = name.split(":")[3]
            if asset == "BTCUSD":
                return tail(1449)
            return tail(1448 if asset == "EURUSD" else 1460, str(sources[asset]["instrument_id"]))

        redis.hgetall.side_effect = snapshot
        redis.xrange.return_value = [("1-0", {})]
        redis.xread.side_effect = [
            [(key, [("2-0", minute(1450, 2000))])],
            [
                (
                    key,
                    [(f"{i}-0", minute(i, 1000 if i < 1456 else i)) for i in range(1451, 1461)],
                ),
                (
                    "candles:42:EURUSD:M1",
                    [(f"1455-{i}", minute(i, i)) for i in range(1449, 1461)],
                ),
            ],
        ]

        def persisted(method, url, params):
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            return history(1420, params["end_ms"] // MINUTE)

        directory.request.side_effect = persisted
        decisions = feed.follow()

        async def target():
            decision = await anext(decisions)
            assert isinstance(decision, TargetDecision)
            return decision.target_quantity

        self.assertIsNone(await target())
        self.assertIn("EURUSD", feed.waiting)
        self.assertEqual(await target(), 0)
        self.assertIn("EURUSD", feed.waiting)
        self.assertEqual(await target(), 1)
        self.assertFalse(feed.waiting)

        # Rejoining EURUSD returns a revision published after a queued traded close.
        redis.xread.side_effect = [
            [("candles:42:EURUSD:M1", [("1461-0", {"event": "interrupted"})])],
            [
                (
                    f"candles:42:{asset}:M1",
                    [
                        (f"{i if asset == "BTCUSD" else i - 1}-1", minute(i, i))
                        for i in range(1461, 1471)
                    ],
                )
                for asset in ["BTCUSD", *sources]
                if asset != "EURUSD"
            ],
        ]
        redis.hgetall.return_value = dict(
            tail(1470, str(sources["EURUSD"]["instrument_id"])), cursor="1465-0"
        )
        redis.hgetall.side_effect = None
        self.assertIsNone(await target())
        self.assertIn("EURUSD", feed.waiting)
        self.assertEqual(await target(), 1)
        self.assertFalse(feed.waiting)

        # A rejoin can see the live cursor before ingestion has backfilled an older minute.
        redis.hgetall.side_effect = lambda name: tail(
            1464 if "BTCUSD" in name else 1470,
            str(sources.get(name.split(":")[3], {}).get("instrument_id", "7")),
        )
        redis.xread.side_effect = [
            [(key, [("5-0", minute(1465, 1465))])],
            [(key, [(str(i) + "-0", minute(i, i)) for i in range(1466, 1471)])],
        ]
        recovered = False

        async def replay(method, url, params):
            if url.endswith("EURUSD") and not recovered:
                rows = history(1420, params["end_ms"] // MINUTE)
                return [row for row in rows if row["timestamp_ms"] != 1442 * MINUTE]
            return persisted(method, url, params)

        directory.request.side_effect = replay
        decisions = feed.follow()
        self.assertIsNone(await target())
        recovered = True
        self.assertEqual(await target(), 1)

        # Both markets lack the predecessor required to seed the new UTC day.
        redis.xread.side_effect = [
            [(key, [("5-0", minute(1465, 1465))])],
            [(key, [(f"{i}-0", minute(i, i)) for i in range(1466, 1471)])],
        ]
        recovered = False

        def missing_predecessor(method, url, params):
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            first = 1420 if recovered else 1440
            return history(first, params["end_ms"] // MINUTE)

        directory.request.side_effect = missing_predecessor
        decisions = feed.follow()
        self.assertIsNone(await target())
        self.assertIn("BTCUSD", feed.waiting)
        self.assertIn("EURUSD", feed.waiting)
        recovered = True
        self.assertEqual(await target(), 1)
        self.assertFalse(feed.waiting)

    async def test_catalog_outputs_match_batch_and_interruption_keeps_cancellation(self):
        from domain.enums import OrderSide
        from domain.orders import EntryOrder, OrderAction, OrderCommand
        from indicator_engine.builtin_catalog import BUILTIN_CATALOG
        from strategies.base import IndicatorFeatureRequirement
        from strategies.examples.sma_crossover import build_sma_crossover_strategy
        from strategies.orders import OrderStrategyModel

        observed = {}

        def evaluate(boundary, previous, current):
            observed[boundary] = current
            order = EntryOrder("new", OrderSide.BUY, 1, 1)
            return [
                OrderCommand(boundary, OrderAction.SUBMIT, "new", order),
                OrderCommand(boundary, OrderAction.CANCEL, "old"),
            ]

        requirements = []
        assets = []
        for registration in BUILTIN_CATALOG:
            spec = registration.implementation().spec
            assets.extend(spec.required_assets or [])
            for output in spec.outputs:
                requirements.append(
                    IndicatorFeatureRequirement(
                        spec.id + "_" + output,
                        spec.id,
                        output,
                        {key: value["default"] for key, value in spec.parameters.items()},
                        output_asset=spec.output_assets[0] if spec.output_assets else None,
                    )
                )
        strategy = build_sma_crossover_strategy()
        strategy.indicator_requirements = tuple(requirements)
        strategy.feature_specs = tuple(item.feature_name for item in requirements)
        strategy.order_model = OrderStrategyModel(lambda *_: [], evaluate)
        sources = {
            asset: dict(market_id=i, instrument_id=str(i), timeframe="M1")
            for i, asset in enumerate(assets, 10)
        }
        config = dict(
            symbol="BTCUSD",
            timeframe="M1",
            inputs=sources,
            execution=dict(allowed_directions="long_only"),
        )
        redis = AsyncMock()
        redis.hgetall.side_effect = lambda name: tail(
            1519, str(sources.get(name.split(":")[3], {}).get("instrument_id", "7"))
        )
        redis.xrange.return_value = [("1-0", {})]
        primary = "candles:42:BTCUSD:M1"
        stream_keys = [primary, *[f"candles:42:{asset}:M1" for asset in assets]]
        redis.xread.side_effect = [
            [
                (key, [(("3-0" if key == primary else "2-0"), minute(1520, 1520))])
                for key in stream_keys
            ],
            [
                (key, [(("5-0" if key == primary else "4-0"), minute(1521, 1521))])
                for key in stream_keys
            ],
            [
                (primary, [("7-0", minute(1522, 1522))]),
                (stream_keys[-1], [("6-0", {"event": "interrupted"})]),
            ],
        ]
        directory = AsyncMock(database_url="http://db")
        repaired = False

        def persisted(method, url, params):
            if "/recoveries/" in url:
                return dict(guard=None, pending=None)
            first = 1439 if url.endswith("BTCUSD") and not repaired else 1300
            return history(first, params["end_ms"] // MINUTE)

        directory.request.side_effect = persisted
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            strategy,
        )
        decisions = feed.follow()
        warming = await anext(decisions)
        assert isinstance(warming, OrderDecision)
        self.assertEqual([cmd.action for cmd in warming.commands], [OrderAction.CANCEL])
        self.assertEqual(feed.waiting, "BTCUSD")
        repaired = True
        ready = await anext(decisions)
        self.assertFalse(feed.waiting)
        assert isinstance(ready, OrderDecision)
        self.assertEqual(len(ready.commands), 2)
        bars = pd.DataFrame(history(1318, 1521)).assign(symbol="BTCUSD")
        expected = build_feature_frame(
            bars=bars,
            strategy=strategy,
            timeframe="M1",
            feature_bars={asset: bars.assign(symbol=asset) for asset in assets},
        )
        for item in requirements:
            with self.subTest(feature=item.feature_name):
                self.assertAlmostEqual(
                    observed[1521 * MINUTE][item.feature_name], expected.iloc[-1][item.feature_name]
                )
        interrupted = await anext(decisions)
        assert isinstance(interrupted, OrderDecision)
        self.assertEqual([cmd.action for cmd in interrupted.commands], [OrderAction.CANCEL])
