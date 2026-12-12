import asyncio
import importlib
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from main import create_app
from strategies.examples.sma_crossover import build_sma_crossover_strategy
from strategies.registry import register_strategy
from workspace import Supervisor

MINUTE = 60_000
PRICES = [*range(121, 100, -1), *range(102, 116), *range(114, 98, -1)]
CONFIRMATION = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}


def candle(index):
    price = PRICES[index // 5]
    return dict(t=str(index * MINUTE), o=price, h=price, l=price, c=price, v=1)


@register_strategy("daily_capture_test", provides=())
def daily_capture():
    from dataclasses import replace

    model = build_sma_crossover_strategy()
    fast, slow = model.indicator_requirements
    return replace(
        model,
        strategy_id="daily_capture_test",
        indicator_requirements=(replace(fast, capture_at_utc_minute=481), slow),
    )


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = asyncio.Queue()
        self.redis = AsyncMock()
        self.redis.get.return_value = "broker"
        self.redis.xadd.return_value = "20-0"
        self.redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})]
        self.redis.xread.side_effect = self.read
        self.redis.hgetall.return_value = dict(
            current=json.dumps(candle(149)),
            previous=json.dumps(candle(148)),
            cursor="10-0",
            instrument="7",
            environment="demo",
            continuity="session",
        )
        self.account = dict(
            accountId="42",
            environment="demo",
            mode="HEDGED",
            permission="Trading",
            broker="Example",
            currency="USD",
            balance="42",
            equity="42",
            unrealized="0",
            usedMargin="0",
            freeMargin="42",
            positions=[],
            orders=[],
            deals=[],
            moreDeals=False,
            time=149 * MINUTE,
            historyFrom=0,
            cursor="10-0",
            symbols={"7": "BTCUSD"},
            session="broker",
            balanceVersion=0,
        )
        self.config = dict(
            strategy_id="sma_crossover",
            strategy_version=2,
            symbol="BTCUSD",
            timeframe="M5",
            parameters=dict(fast_window=8, slow_window=21),
            execution=dict(allowed_directions="long_only"),
        )
        self.started_ms = 149 * MINUTE + 10
        self.history = []
        self.path = "/bots/demo/42/1"
        supervisor = Supervisor(self.redis, self.redis, limit=17)
        self.addAsyncCleanup(supervisor.close)
        app = create_app(
            "http://broker",
            httpx.MockTransport(self.upstream),
            supervisor,
            database_url="http://db",
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def read(self, streams, **kwargs):
        key = next(iter(streams))
        if key.startswith("account-events"):
            await asyncio.Future()
        self.assertEqual(key, "candles:42:BTCUSD:M1")
        batch = await self.events.get()
        return [] if batch[0][0] == streams[key] else [(key, batch)]

    def upstream(self, request):
        path = request.url.path
        snapshots = {
            "/symbols/": [dict(symbolId=7, symbolName="BTCUSD")],
            "/accounts/configured": self.account,
            "/manual-actions": [],
        }
        if path in snapshots:
            result = snapshots[path]
        elif path == "/connections":
            result = [
                dict(
                    account_id="42",
                    environment="demo",
                    ready=True,
                    broker_name="Example",
                    mode="HEDGED",
                )
            ]
        elif path == "/bots/demo/42":
            result = [
                dict(id=1, instrument_id="7", configuration=self.config, history=self.history)
            ]
        elif path == "/markets":
            result = [
                dict(
                    symbol_id=9,
                    source_type="broker",
                    broker_provider="ctrader",
                    broker_account_id="42",
                    broker_environment="demo",
                    broker_symbol_id=7,
                    symbol="BTCUSD",
                )
            ]
        elif path == "/candles/BTCUSD":
            self.assertEqual(request.url.params["market_id"], "9")
            result = [
                dict(timestamp_ms=i * MINUTE, open=p, high=p, low=p, close=p, volume=1)
                for i in range(149)
                for p in (PRICES[i // 5],)
            ]
        elif path == self.path + "/start":
            if not self.history:
                self.history.append(
                    dict(**json.loads(request.content), started_ms=self.started_ms, ended_ms=None)
                )
            result = self.history[0]
        elif path == self.path + "/stop":
            self.history[0]["ended_ms"] = 221 * MINUTE
            result = self.history[0]
        else:
            self.fail(str(request.url))
        return httpx.Response(200, json=result)

    def archive(self, example):
        root = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [str(root / "backtester/src"), *sys.path]):
            catalog = importlib.import_module("adapters.strategy_catalog")

        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, STRATEGY_ARCHIVE_DIR=str(folder)))
        source = root / "libs/strategy_engine/src/strategies/examples" / (example + ".py")
        file = folder / "mine.py"
        file.write_text(source.read_text().replace(f'"{example}"', '"mine"'))

        def reload():
            with patch.dict(os.environ, STRATEGY_PRIVATE_DIR=str(folder)):
                return catalog.reload_private_strategies()

        self.assertEqual(reload(), [])
        return file, reload

    async def test_accepted_revision_survives_reload_and_reconnect(self):
        file, reload = self.archive("sma_crossover")
        self.config.update(strategy_id="mine", strategy_version=1)
        original = file.read_text()
        file.write_text("invalid(")
        self.assertIn("mine.py:1:", reload()[0])
        start = self.path + "/start"
        (await self.client.post(start, json=CONFIRMATION)).raise_for_status()

        async def versions():
            catalog = (await self.client.get("/bots/catalog")).json()
            return [
                s["strategy_version"] for s in catalog["strategies"] if s["strategy_id"] == "mine"
            ]

        self.assertEqual(await versions(), [1])
        file.write_text(original.replace('"window": fast_window', '"window": 5'))
        self.assertEqual(reload(), [])
        self.assertEqual(await versions(), [2])
        for available in (True, False):
            if not available:
                file.unlink()
                self.assertEqual(reload(), [])
                self.assertEqual(await versions(), [])
            response = await self.client.post(start, json=dict(execution_id=str(uuid4())))
            self.assertEqual(response.status_code, 409)
            self.assertIn("revision", response.json()["detail"])

        await self.events.put([("11-0", {"event": "interrupted"})])
        await self.events.put([("150-0", candle(150))])
        async with asyncio.timeout(6):
            while True:
                await asyncio.sleep(0.05)
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if bot["targets"]:
                    break
        self.assertEqual(bot["targets"], [dict(boundary_ms=150 * MINUTE, target=1)])
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        response = await self.client.post(start, json=dict(execution_id=str(uuid4())))
        self.assertEqual(response.status_code, 409)

    async def test_private_order_review_keeps_parameter_labels(self):
        self.archive("opening_range_breakout")
        draft = dict(
            name="Opening range",
            instrument_id="7",
            timeframe="M5",
            strategy_id="mine",
            strategy_version=1,
            parameters=dict(start_time="08:00", end_time="08:30", close_time="15:00"),
            execution=dict(
                sizing=dict(mode="units", value="1", leverage="1"),
                stop_loss=dict(mode="strategy"),
                take_profit=dict(mode="strategy"),
                allowed_directions="long_and_short",
            ),
        )
        response = await self.client.post("/bots/demo/42/preview", json=draft)
        review = response.raise_for_status().json()["configuration"]
        self.assertEqual(review["parameters"], draft["parameters"])
        self.assertEqual(review["execution_mode"], "orders")
        self.assertEqual(review["parameter_labels"]["start_time"], "Range start (UTC)")

    async def test_review_and_start_require_aligned_daily_capture(self):
        self.config.update(strategy_id="daily_capture_test", strategy_version=1, parameters={})
        execution = dict(
            allowed_directions="long_only",
            sizing=dict(mode="units", value="1", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        for timeframe, preview, start in (("M5", 422, 409), ("M1", 200, 200)):
            self.config["timeframe"] = timeframe
            draft = dict(self.config, name="Daily", instrument_id="7", execution=execution)
            del draft["symbol"]
            review = await self.client.post("/bots/demo/42/preview", json=draft)
            self.assertEqual(review.status_code, preview, review.text)
            result = await self.client.post(self.path + "/start", json=CONFIRMATION)
            self.assertEqual(result.status_code, start, result.text)
            self.assertEqual(len(self.history), int(timeframe == "M1"))

    async def test_start_bridges_the_open_during_persistence_once(self):
        initial = self.redis.hgetall.return_value
        advanced = dict(
            initial,
            current=json.dumps(candle(150)),
            previous=json.dumps(candle(149)),
            cursor="150-0",
        )
        self.redis.hgetall.side_effect = lambda key: advanced if self.history else initial
        for started, expected in (
            (149 * MINUTE + 10, [dict(boundary_ms=150 * MINUTE, target=1)]),
            (150 * MINUTE, []),
        ):
            with self.subTest(started=started):
                self.started_ms = started
                confirmation = dict(execution_id=str(uuid4()))
                self.history.clear()
                (await self.client.post(self.path + "/start", json=confirmation)).raise_for_status()
                for i in range(150, 221):
                    await self.events.put([(str(i) + "-0", candle(i))])
                async with asyncio.timeout(5):
                    while True:
                        await asyncio.sleep(0.01)
                        bot = (await self.client.get("/bots/demo/42")).json()[0]
                        if bot["targets"] and bot["targets"][-1]["boundary_ms"] == 220 * MINUTE:
                            break
                self.assertEqual(
                    bot["targets"], [*expected, dict(boundary_ms=220 * MINUTE, target=0)]
                )
                (await self.client.post(self.path + "/stop", json=confirmation)).raise_for_status()

    async def test_unattended_targets_at_next_open_and_stop(self):
        start = self.path + "/start"
        self.account["permission"] = "Monitoring only"
        self.assertEqual((await self.client.post(start, json=CONFIRMATION)).status_code, 403)
        self.account["permission"] = "Trading"
        self.config["strategy_version"] = 1
        self.assertEqual((await self.client.post(start, json=CONFIRMATION)).status_code, 409)
        self.config["strategy_version"] = 2
        for _ in range(2):
            (await self.client.post(start, json=CONFIRMATION)).raise_for_status()
        for i in range(150, 221):
            await self.events.put([(str(i) + "-0", candle(i))])
        async with asyncio.timeout(5):
            while True:
                await asyncio.sleep(0.01)
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if len(bot["targets"]) >= 2:
                    break
        self.assertEqual(
            bot["targets"],
            [dict(boundary_ms=150 * MINUTE, target=1), dict(boundary_ms=220 * MINUTE, target=0)],
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        self.redis.xadd.assert_any_await(
            "workspace:v1:demo:42", {"kind": "bot", "id": "1"}, maxlen=17, approximate=True
        )
