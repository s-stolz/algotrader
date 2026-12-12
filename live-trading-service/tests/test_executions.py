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
            positionUpdates=dict[str, int](),
        )
        self.config: dict = dict(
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
            if hasattr(self, "facts"):
                batch = await self.facts.get()
                return [(key, [(str(i) + "-1", fact) for i, fact in enumerate(batch)])]
            await asyncio.Future()
        self.assertEqual(key, "candles:42:BTCUSD:M1")
        batch = await self.events.get()
        return [] if batch[0][0] == streams[key] else [(key, batch)]

    def upstream(self, request):
        path = request.url.path
        snapshots = {
            "/symbols/": [dict(symbolId=7, symbolName="BTCUSD")],
            "/accounts/demo/42": self.account,
            "/manual-actions": [],
        }
        if path.startswith("/manual-actions") and request.method != "GET":
            return self.manual(request)
        if path in snapshots:
            result = snapshots[path]
        elif path == "/connections":
            result = [
                dict(
                    account_id="42",
                    environment="demo",
                    ready=True,
                    broker_name="Example",
                    mode="hedged",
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
            return self.trading(request)
        return httpx.Response(200, json=result)

    def manual(self, request):
        body = json.loads(request.content)
        if request.method == "POST":
            self.action = dict(body, status="pending")
            return httpx.Response(201, json=self.action)
        self.action.update(body)
        return httpx.Response(200, json=self.action)

    def trading(self, request):
        path = request.url.path
        if path == "/accounts/actions":
            if not self.missed_close:
                self.facts.put_nowait(
                    [dict(kind="removePosition", id="35", time=str(151 * MINUTE))]
                )
            result = dict(status="pending", orderId="81")
        elif path == "/accounts/actions/readback":
            result = dict(status="confirmed")
        elif path == self.path + "/commands":
            self.intents.append(json.loads(request.content))
            result = dict(status="pending")
        elif path.startswith(self.path + "/commands/"):
            update = json.loads(request.content)
            if "fill" in update:
                self.fills.append(update["fill"])
            result = dict(status="filled" if "fill" in update else "pending")
        elif path == "/accounts/demo-orders":
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["X-Account-Id"], "42")
            self.assertEqual(json.loads(request.content)["account_id"], "42")
            if request.url.params.get("check"):
                result = dict(tick_size="0.01")
            else:
                command = json.loads(request.content)
                self.assertEqual(self.intents[-1]["command_id"], command["command_id"])
                self.sent.append(command)
                result = dict(status="pending", order_id=str(9 + len(self.sent)))
                if len(self.sent) == 1 and self.entry_result:
                    return self.refusal or httpx.Response(200, json=self.entry_result)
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
            self.assertEqual(catalog["accounts"][0]["mode"], "hedged")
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

    async def test_rsi_preview_ignores_only_inactive_exit_parameters(self):
        draft = dict(
            name="Momentum",
            instrument_id="7",
            timeframe="M5",
            strategy_id="rsi_momentum",
            strategy_version=1,
            parameters=dict(atr_stop_multiple=1.5, target_multiple=-1),
            execution=dict(
                sizing=dict(mode="units", value="0.05", leverage="1"),
                stop_loss=dict(mode="strategy"),
                take_profit=dict(mode="ticks", value="80"),
                allowed_directions="long_and_short",
            ),
        )
        preview = await self.client.post("/bots/demo/42/preview", json=draft)
        parameters = preview.raise_for_status().json()["configuration"]["parameters"]
        self.assertNotIn("target_multiple", parameters)
        self.assertEqual(parameters["atr_stop_multiple"], 1.5)

    async def test_rsi_native_exit_allows_the_next_fresh_short(self):
        await self.replay_rsi(protective_exit=True)

    async def test_rsi_reduction_keeps_protections_and_blocks_reversal_until_flat(self):
        await self.replay_rsi(protective_exit=False)

    async def replay_rsi(self, protective_exit):
        self.config.update(
            strategy_id="rsi_momentum",
            strategy_version=1,
            parameters=dict(
                rsi_period=10,
                rsi_upper=65,
                rsi_lower=35,
                atr_period=14,
                atr_stop_multiple=1.5,
                target_multiple=2,
            ),
            execution=dict(
                allowed_directions="long_and_short",
                sizing=dict(mode="units", value="0.05", leverage="1"),
                stop_loss=dict(mode="strategy"),
                take_profit=dict(mode="strategy"),
            ),
        )
        import pandas as pd
        from domain.enums import StrategySignal
        from strategies.examples.rsi_momentum import build_rsi_momentum
        from strategy_engine.indicators import build_feature_frame
        from strategy_engine.order_bars import feature_matrix

        strategy = build_rsi_momentum(**self.config["parameters"])
        bars = pd.DataFrame(
            [
                dict(
                    timestamp_ms=i * 5 * MINUTE,
                    symbol="BTCUSD",
                    open=p,
                    high=p,
                    low=p,
                    close=p,
                    volume=5,
                )
                for i, p in enumerate(PRICES[:43])
            ]
        )
        frame = build_feature_frame(bars=bars, strategy=strategy, timeframe="M5")
        batch = strategy.decision_model(feature_matrix(frame, "BTCUSD"))
        expected = [
            (i + 1, int(value))
            for i, value in enumerate(batch.signals_by_symbol["BTCUSD"])
            if value
        ]
        self.assertEqual(
            expected, [(31, StrategySignal.OPEN_LONG), (43, StrategySignal.OPEN_SHORT)]
        )
        self.sent, self.fills, self.intents = [], [], []
        self.entry_result = None
        self.facts = asyncio.Queue()
        confirmation = dict(CONFIRMATION, demo_orders=True)
        (await self.client.post(self.path + "/start", json=confirmation)).raise_for_status()
        for i in range(150, 156):
            await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: self.sent)
        buy = self.sent[0]
        self.assertEqual(
            (buy["side"], buy["quantity"], buy["boundary_ms"]), ("BUY", "0.05", 155 * MINUTE)
        )
        self.assertEqual((buy["stop_distance"], buy["target_distance"]), ("1.47", "2.94"))
        self.assertEqual(self.intents[0]["target_distance"], "2.94")
        fill = dict(
            kind="deal",
            instrumentId="7",
            id="55",
            orderId="10",
            positionId="35",
            quantity="0.05",
            side="BUY",
            price="112.20",
            time=str(155 * MINUTE),
        )
        row = dict(
            kind="position",
            instrumentId="7",
            id="35",
            side="BUY",
            price="112.20",
            quantity="0.05",
            time=fill["time"],
        )
        await self.facts.put([fill])
        await self.wait_for_demo(lambda: self.fills)

        async def reason():
            return (await self.client.get("/bots/demo/42")).json()[0]["reason"]

        self.assertIn("Protection unconfirmed", await reason())
        await self.facts.put([row])
        async with asyncio.timeout(4):
            while "Stop-loss missing" not in await reason():
                await asyncio.sleep(0.01)
        protected = dict(row, time=str(156 * MINUTE), stopLoss="110.73", takeProfit="115.14")
        await self.facts.put([protected])
        await self.wait_for_demo(
            lambda: any(
                c.args[1].get("stopLoss") == "110.73" for c in self.redis.xadd.await_args_list
            )
        )
        self.assertEqual(await reason(), "")
        if protective_exit:
            await self.facts.put(
                [
                    dict(
                        fill,
                        id="56",
                        side="SELL",
                        orderId="11",
                        price="115.14",
                        time=str(160 * MINUTE),
                    ),
                    dict(kind="removePosition", id="35", time=str(160 * MINUTE)),
                ]
            )
        else:
            await self.facts.put([dict(protected, quantity="0.03", time=str(160 * MINUTE))])
        for i in range(156, 216):
            await self.events.put([(str(i) + "-0", candle(i))])
        if protective_exit:
            await self.wait_for_demo(lambda: len(self.sent) == 2)
            sell = self.sent[1]
            self.assertEqual(
                (sell["side"], sell["quantity"], sell["boundary_ms"]),
                ("SELL", "0.05", 215 * MINUTE),
            )
            self.assertEqual((sell["stop_distance"], sell["target_distance"]), ("1.49", "2.98"))
        else:
            async with asyncio.timeout(4):
                while len((await self.client.get("/bots/demo/42")).json()[0]["targets"]) < 2:
                    await asyncio.sleep(0.01)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        if not protective_exit:
            self.assertEqual(len(self.sent), 1)
            account = (await self.client.get("/account?environment=demo&account_id=42")).json()
            self.assertEqual(account["positions"][0]["quantity"], "0.03")
            self.assertEqual(account["positions"][0]["takeProfit"], "115.14")

    async def test_demo_full_manual_close_survives_reconnect_until_a_fresh_signal(self):
        await self.replay_demo(full_close=True)

    async def test_demo_reverses_only_its_remaining_units(self):
        await self.replay_demo(full_close=False)

    async def test_rejected_demo_entry_allows_next_crossover(self):
        await self.replay_demo(
            full_close=False, entry_result=dict(status="rejected", reason="NO_MONEY")
        )

    async def test_permission_refusal_does_not_block_the_next_crossover(self):
        await self.replay_demo(
            full_close=False,
            entry_result=dict(status="rejected", reason="Monitoring only"),
            refusal=httpx.Response(403, json={"detail": "Monitoring only"}),
        )

    async def test_unavailable_broker_can_confirm_it_never_dispatched(self):
        await self.replay_demo(
            full_close=False,
            entry_result=dict(status="rejected", reason="Unavailable"),
            refusal=httpx.Response(
                503, headers={"X-Broker-Dispatch": "not-sent"}, json={"detail": "Unavailable"}
            ),
        )

    async def test_broker_outage_after_possible_dispatch_keeps_the_entry_for_recovery(self):
        await self.replay_demo(
            full_close=True,
            entry_result=dict(status="unknown"),
            refusal=httpx.Response(503, json={"detail": "Unavailable"}),
        )

    async def test_demo_recovers_missed_entry_without_resubmitting(self):
        await self.replay_demo(full_close=True, entry_result=dict(status="unknown"))

    async def test_demo_recovers_missed_manual_removal(self):
        await self.replay_demo(full_close=True, missed_close=True)

    async def test_demo_recovers_missed_manual_reduction(self):
        await self.replay_demo(full_close=False, missed_close=True)

    async def replay_demo(self, full_close, entry_result=None, missed_close=False, refusal=None):
        self.refusal = refusal
        self.missed_close = missed_close
        self.entry_result = entry_result
        self.config["execution"].update(
            allowed_directions="long_and_short",
            sizing=dict(mode="units", value="0.05", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        self.intents = []
        self.sent = []
        self.fills = []
        self.facts = asyncio.Queue()
        start = self.path + "/start"
        confirmation = dict(CONFIRMATION, demo_orders=True)
        self.account["mode"] = "NETTED"
        self.assertEqual((await self.client.post(start, json=confirmation)).status_code, 409)
        self.account.update(mode="HEDGED", session="updated")
        self.redis.get.return_value = "updated"
        (await self.client.post(start, json=confirmation)).raise_for_status()
        await self.events.put([("150-0", candle(150))])

        await self.wait_for_demo(lambda: self.sent)
        self.assertEqual(self.sent[0]["quantity"], "0.05")
        self.assertEqual(self.sent[0]["side"], "BUY")
        self.assertEqual(self.intents[0]["boundary_ms"], 150 * MINUTE)
        if entry_result and entry_result["status"] == "rejected":
            bot = (await self.client.get("/bots/demo/42")).json()[0]
            self.assertEqual(bot["reason"], entry_result["reason"])
            await self.next_crossover()
            self.assertEqual(self.sent[1]["boundary_ms"], 220 * MINUTE)
            self.assertEqual(self.sent[1]["side"], "SELL")
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            return
        fill = dict(
            kind="deal",
            instrumentId="7",
            side="BUY",
            quantity="0.05",
            time=str(150 * MINUTE),
            price="101.20",
            orderId="10",
            positionId="35",
            id="55",
        )
        row = dict(
            kind="position",
            instrumentId="7",
            side="BUY",
            quantity="0.05",
            price="101.20",
            time=fill["time"],
            id="35",
        )
        if entry_result:
            fill["clientOrderId"] = self.sent[0]["command_id"]
            recovered = dict(fill, symbol="BTCUSD", time=150 * MINUTE)
            self.account.update(
                time=150 * MINUTE,
                positions=[dict(row, symbol="BTCUSD", time=150 * MINUTE)],
                deals=[dict(recovered, id="54", orderId="9", clientOrderId="other"), recovered],
            )
            (
                await self.client.get("/account?refresh=true&environment=demo&account_id=42")
            ).raise_for_status()
        else:
            await self.facts.put([fill, fill, row, dict(row, id="99")])
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual(self.fills[0]["deal_id"], "55")
        self.assertEqual(len(self.sent), 1)
        positions = [dict(row, id="99", symbol="BTCUSD", time=150 * MINUTE)]
        if full_close or missed_close:
            self.account.update(
                time=150 * MINUTE,
                positions=[*positions, dict(row, symbol="BTCUSD", time=150 * MINUTE)],
                deals=[dict(fill, symbol="BTCUSD", time=150 * MINUTE)],
            )
            (
                await self.client.get("/account?refresh=true&environment=demo&account_id=42")
            ).raise_for_status()
            with patch("workspace.time") as clock:
                clock.time_ns.return_value = (150 * MINUTE + 200) * 1_000_000
                response = await self.client.post(
                    "/actions",
                    json=dict(
                        accountId="42",
                        environment="demo",
                        commandId=str(uuid4()),
                        action="close",
                        targetId="35",
                        instrumentId="7",
                        side="BUY",
                        remaining="0.05",
                        quantity="0.05" if full_close else "0.02",
                    ),
                )
            self.assertEqual(response.raise_for_status().json()["status"], "confirmed")
        if full_close and not missed_close:
            await self.wait_for_demo(
                lambda: any(
                    c.args[1].get("kind") == "removePosition"
                    for c in self.redis.xadd.await_args_list
                )
            )
        if not full_close:
            reduced = dict(row, quantity="0.03", time=str(151 * MINUTE))
            positions.append(dict(reduced, symbol="BTCUSD", time=151 * MINUTE))
        if not full_close and not missed_close:
            await self.facts.put([reduced])
            await self.wait_for_demo(
                lambda: any(
                    c.args[1].get("quantity") == "0.03" for c in self.redis.xadd.await_args_list
                )
            )
        self.account.update(
            time=151 * MINUTE,
            positions=positions,
            positionUpdates={} if full_close else {"35": 151 * MINUTE},
            deals=[dict(fill, symbol="BTCUSD", time=150 * MINUTE)],
        )
        (
            await self.client.get("/account?refresh=true&environment=demo&account_id=42")
        ).raise_for_status()
        await self.next_crossover()
        self.assertEqual(len(self.fills), 1)
        if full_close:
            self.assertEqual(self.sent[1]["boundary_ms"], 220 * MINUTE)
            self.assertEqual(self.sent[1]["side"], "SELL")
            self.assertIsNone(self.sent[1]["close_id"])
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            return
        self.assertEqual((self.sent[1]["close_id"], self.sent[1]["quantity"]), ("35", "0.03"))
        exit_fill = dict(
            fill, orderId="11", id="56", side="SELL", quantity="0.03", time=str(220 * MINUTE)
        )
        await self.facts.put(
            [exit_fill, dict(kind="removePosition", id="35", time=exit_fill["time"])]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2]["side"], "SELL")
        self.assertEqual(self.sent[2]["quantity"], "0.05")
        self.assertEqual(
            [i["boundary_ms"] for i in self.intents], [150 * MINUTE, 220 * MINUTE, 220 * MINUTE]
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def wait_for_demo(self, predicate):
        async with asyncio.timeout(4):
            while not predicate():
                await asyncio.sleep(0.01)

    async def next_crossover(self):
        for i in range(151, 221):
            await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: len(self.sent) == 2)

    async def test_saved_windows_change_the_batch_and_unattended_decisions_together(self):
        import pandas as pd
        from strategy_engine.indicators import build_feature_frame
        from strategy_engine.order_bars import feature_matrix

        frame = pd.DataFrame(
            [
                dict(
                    timestamp_ms=i * 5 * MINUTE,
                    symbol="BTCUSD",
                    open=p,
                    high=p,
                    low=p,
                    close=p,
                    volume=5,
                )
                for i, p in enumerate(PRICES)
            ]
        )

        def batch(parameters):
            strategy = build_sma_crossover_strategy(**parameters)
            features = build_feature_frame(bars=frame, strategy=strategy, timeframe="M5")
            decisions = strategy.decision_model(feature_matrix(features, "BTCUSD"))
            return [
                dict(boundary_ms=(index + 1) * 5 * MINUTE, target=int(value))
                for index, value in enumerate(decisions.signals_by_symbol["BTCUSD"])
                if value
            ]

        expected = batch(self.config["parameters"])
        self.assertEqual([x["boundary_ms"] for x in expected], [150 * MINUTE, 220 * MINUTE])
        self.assertEqual([x["boundary_ms"] for x in batch({})], [145 * MINUTE, 215 * MINUTE])
        self.config["execution"]["allowed_directions"] = "long_and_short"
        (await self.client.post(self.path + "/start", json=CONFIRMATION)).raise_for_status()
        for i in range(150, 221):
            await self.events.put([(str(i) + "-0", candle(i))])
        async with asyncio.timeout(5):
            while True:
                await asyncio.sleep(0.02)
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if len(bot["targets"]) >= 2:
                    break
        self.assertEqual(bot["targets"], expected)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
