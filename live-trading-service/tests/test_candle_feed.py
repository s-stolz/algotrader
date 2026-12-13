import json
import unittest
from unittest.mock import AsyncMock

import pandas as pd
from candle_feed import MINUTE, CandleFeed
from executions import revision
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
        from workspace import ContinuityError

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

    async def test_daily_basket_holds_entries_on_late_input_but_keeps_exits(self):
        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from strategies.base import (
            BarStrategyModel,
            IndicatorFeatureRequirement,
            StrategyDefinition,
        )
        from strategies.conditions import ConditionRule

        model = BarStrategyModel(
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
        redis = AsyncMock()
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
        directory = AsyncMock(database_url="http://db")
        directory.request.side_effect = lambda *args, params: history(
            1420, params["end_ms"] // MINUTE
        )
        feed = CandleFeed(
            directory,
            redis,
            dict(environment="demo", accountId="42"),
            dict(configuration=config, instrument_id="7"),
            9,
            strategy,
        )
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

        async def replay(*args, params):
            rows = history(1420, params["end_ms"] // MINUTE)
            if args[1].endswith("EURUSD") and not recovered:
                return [row for row in rows if row["timestamp_ms"] != 1442 * MINUTE]
            return rows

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
