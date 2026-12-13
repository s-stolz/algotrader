import asyncio
import importlib
import json
import os
import sys
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from live_trading.accounts.workspace import Supervisor
from live_trading.bots.bot_configuration import Draft
from live_trading.main import create_app
from strategies.examples.sma_crossover import build_sma_crossover_strategy
from strategies.registry import register_strategy

MINUTE = 60_000
PRICES = [*range(121, 100, -1), *range(102, 116), *range(114, 98, -1), *range(100, 120)]
CONFIRMATION = {"execution_id": 1}
START = {"request_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}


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
        self.blocked_close: httpx.Response | None = None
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
        self.clock = self.enterContext(patch("live_trading.execution.demo_execution.time"))
        self.clock.time_ns.return_value = 150 * MINUTE * 1_000_000
        self.account: dict = dict(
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
            protections=dict[str, dict](),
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
        self.lose_fill_response = False
        self.execution_count = 0
        self.history: list[dict] = []
        self.history_end = 149
        self.path = "/bots/demo/42/1"
        supervisor = Supervisor(self.redis, self.redis, limit=17)
        self.addAsyncCleanup(supervisor.close)
        app = create_app(
            "http://broker",
            httpx.MockTransport(self.transport),
            supervisor,
            database_url="http://db",
        )
        self.app = app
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

    async def transport(self, request):
        if request.url.path == "/bot-recovery":
            for run in self.history:
                run.update(ended_ms=151 * MINUTE, end_reason="Service restart")
            result = [dict(account_id="42", environment="demo")] if self.history else []
            return httpx.Response(200, json=result)
        if request.url.path.startswith("/recoveries/"):
            return httpx.Response(200, json=dict(guard=None, pending=None))
        result = await self.upstream_response(request)
        result = await self.paired_order_response(request, result)
        if request.url.path == self.path + "/commands" and hasattr(self, "release_close"):
            result = await self.acknowledge_close(request, result)
        if self.lose_fill_response and request.method == "PATCH" and self.fills:
            self.lose_fill_response = False
            return httpx.Response(503)
        if hasattr(self, "delayed"):
            if request.url.path == "/accounts/demo-orders" and not request.url.params:
                await self.delayed.wait()
            if request.method == "PATCH" and "/commands/" in request.url.path:
                if not self.saved:
                    self.saved.append(None)
                    return httpx.Response(503)
                self.saved.append(json.loads(request.content))
        return result

    async def paired_order_response(self, request, result):
        if request.url.path in (self.path + "/resting", self.path + "/commands") and hasattr(
            self, "sell_admission"
        ):
            if json.loads(request.content)["side"] == "SELL":
                await self.sell_admission.wait()
        if request.url.path == "/accounts/demo-orders" and not request.url.params:
            order = json.loads(request.content)
            if (
                order["side"] == "SELL"
                and order.get("resting", {}).get("action", "submit") == "submit"
            ):
                if hasattr(self, "sell_response"):
                    await self.sell_response.wait()
                if getattr(self, "reject_sell", False):
                    return httpx.Response(200, json=dict(status="rejected", reason="Rejected stop"))
                if getattr(self, "lose_sell", False):
                    return httpx.Response(503)
        return result

    async def upstream_response(self, request):
        if request.url.path == "/accounts/demo/42" and hasattr(self, "snapshots"):
            self.snapshots.append(request)
        if request.method == "PATCH" and getattr(self, "slow_storage", False):
            await asyncio.sleep(0.025)
        if request.url.path == self.path + "/stop" and not self.history:
            return httpx.Response(404, json=dict(detail="Execution not found"))
        result = self.upstream(request)
        if request.url.path == self.path + "/resting" and hasattr(self, "release_reservation"):
            await self.release_reservation.wait()
        if request.url.path == self.path + "/resting" and getattr(self, "lose_intent", None):
            intent = json.loads(request.content)
            if intent["resting"]["action"] == self.lose_intent:
                self.lose_intent = None
                self.history[0]["trades"] = [dict(intent, status="reserved", fills=[])]
                return httpx.Response(503)
        if request.url.path == self.path + "/stop" and getattr(self, "lose_stop", False):
            self.lose_stop = False
            self.history.insert(
                0,
                dict(
                    execution_id=len(self.history) + 2,
                    request_id=str(uuid4()),
                    ended_ms=None,
                    retain_entries=False,
                ),
            )
            return httpx.Response(503)
        if request.url.path == "/bots/demo/42" and getattr(self, "lose_history", False):
            self.lose_history = False
            return httpx.Response(503)
        return result

    async def acknowledge_close(self, request, result):
        await self.release_close.wait()
        if getattr(self, "lose_close_response", False):
            self.lose_close_response = False
            return httpx.Response(503)
        if self.intents[-1]["command_id"] != self.intents[1]["command_id"]:
            return httpx.Response(409, json=dict(detail="Signal already consumed"))
        if hasattr(self, "release_resize") and "reserved_quantity" in json.loads(request.content):
            await self.release_resize.wait()
            if getattr(self, "lose_resize_response", False):
                self.lose_resize_response = False
                return httpx.Response(503)
        return result

    def upstream(self, request):
        path = request.url.path
        snapshots = {
            "/connection": dict(
                environment={"42": "demo", "23": "live"}.get(
                    request.url.params.get("account_id", "")
                ),
                account_id=request.url.params.get("account_id"),
            ),
            "/symbols/": [dict(symbolId=7, symbolName="BTCUSD")],
            "/accounts/demo/42": self.account,
            "/manual-actions": [],
            "/manual-actions/cancellations": getattr(self, "manual_targets", []),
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
                dict(
                    id=1,
                    environment="demo",
                    account_id="42",
                    instrument_id="7",
                    configuration=self.config,
                    history=self.history,
                )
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
            result = getattr(self, "formation", None) or [
                dict(timestamp_ms=i * MINUTE, open=p, high=p, low=p, close=p, volume=1)
                for i in range(self.history_end)
                for p in (PRICES[i // 5],)
            ]
        elif path == self.path + "/start":
            if not self.history or self.history[0]["ended_ms"] is not None:
                self.execution_count += 1
                self.history.insert(
                    0,
                    dict(
                        **json.loads(request.content),
                        execution_id=self.execution_count,
                        started_ms=self.started_ms,
                        ended_ms=None,
                    ),
                )
            result = self.history[0]
        elif path == self.path + "/stop":
            self.history[0]["ended_ms"] = 221 * MINUTE
            body = json.loads(request.content)
            self.history[0]["end_reason"] = body.get("reason")
            self.history[0]["retain_entries"] = body.get("retain_entries", False)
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

    def save_outcome(self, request):
        update = json.loads(request.content)
        if update.get("status") in {"rejected", "cancelled"} and hasattr(self, "rejections"):
            self.rejections.append(update)
            return update
        if "fill" in update:
            if hasattr(self, "attribution"):
                self.attribution[update["fill"]["deal_id"]] = request.url.path
            self.fills.append(update["fill"])
        result = dict(status="filled" if "fill" in update else "pending")
        if hasattr(self, "terminal"):
            if "fill" in update:
                result = dict(status="partial")
            if "executed_quantity" in update:
                self.terminal.append(update)
                result = dict(status="partially filled")
        return result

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
        elif path in (self.path + "/resting", self.path + "/commands"):
            self.intents.append(json.loads(request.content))
            result = dict(status="reserved" if self.intents[-1].get("reserve_only") else "pending")
        elif path.startswith(self.path + "/resting/"):
            self.outcomes[path.split("/")[-1]] = json.loads(request.content)
            result = {}
        elif path.startswith(self.path + "/commands/"):
            result = self.save_outcome(request)
        elif path == "/accounts/demo-orders":
            return self.demo_result(request)
        else:
            self.fail(str(request.url))
        return httpx.Response(200, json=result)

    def demo_result(self, request, account="42", order_id=None):
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["X-Account-Id"], account)
        self.assertEqual(json.loads(request.content)["account_id"], account)
        if request.url.params.get("check"):
            result = dict(
                tick_size="0.01",
                min_volume="0.01",
                max_volume="10",
                step_volume="0.01",
                bid=getattr(self, "bid", "99"),
                ask=getattr(self, "ask", "100"),
                margin=getattr(self, "expected_margin", "2"),
            )
        else:
            command = json.loads(request.content)
            self.assertIn(command["command_id"], {i["command_id"] for i in self.intents})
            if command["close_id"] and self.blocked_close is not None:
                self.blocked_attempts.append(command)
                return self.blocked_close
            self.sent.append(command)
            result = dict(status="pending", order_id=order_id or str(9 + len(self.sent)))
            if command.get("resting", {}).get("action") == "update" and not getattr(
                self, "accept_update", False
            ):
                result = dict(status="rejected", reason="Price changed")
            if command.get("resting", {}).get("action") == "protect" and getattr(
                self, "unknown_protection", False
            ):
                result = dict(status="unknown")
            if command.get("resting", {}).get("action") == "protect" and getattr(
                self, "reject_protection", False
            ):
                result = dict(status="rejected", reason="Rejected protection")
            if len(self.sent) == 1 and self.entry_result:
                return self.refusal or httpx.Response(200, json=self.entry_result)
        return httpx.Response(200, json=result)

    def archive(self, example):
        root = Path(__file__).resolve().parents[4]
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
        (await self.client.post(start, json=START)).raise_for_status()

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
            response = await self.client.post(start, json=dict(request_id=str(uuid4())))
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
        response = await self.client.post(start, json=dict(request_id=str(uuid4())))
        self.assertEqual(response.status_code, 409)

    async def test_private_fixed_units_dispatch_on_a_verified_market(self):
        self.archive("sma_crossover")
        self.config.update(strategy_id="mine", strategy_version=1, execution_mode="targets")
        await self.open_demo()
        self.assertEqual(self.sent[0]["quantity"], "0.05")
        self.assertEqual(self.sent[0]["side"], "BUY")
        self.assertEqual(self.sent[0]["instrument_id"], "7")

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
            result = await self.client.post(self.path + "/start", json=START)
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
                confirmation = dict(request_id=str(uuid4()))
                self.history.clear()
                response = await self.client.post(self.path + "/start", json=confirmation)
                run = response.raise_for_status().json()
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
                stop = dict(execution_id=run["execution_id"])
                (await self.client.post(self.path + "/stop", json=stop)).raise_for_status()

    async def first_recorded_target(self):
        await self.events.put([("150-0", candle(150))])
        async with asyncio.timeout(5):
            while True:
                await asyncio.sleep(0.01)
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if bot["targets"]:
                    break
        self.assertEqual(bot["targets"], [dict(boundary_ms=150 * MINUTE, target=1)])
        subscribers = [
            call
            for call in self.redis.xread.await_args_list
            if call.args[0].get("candles:42:BTCUSD:M1") == "10-0"
        ]
        self.assertEqual(len(subscribers), 1)
        return bot

    async def test_rejected_stop_does_not_block_the_next_execution(self):
        stop = self.path + "/stop"
        start = self.path + "/start"
        for _ in range(2):
            self.assertEqual((await self.client.post(stop, json=CONFIRMATION)).status_code, 404)
        for _ in range(2):
            run = (await self.client.post(start, json=START)).raise_for_status().json()
            self.assertEqual(run["execution_id"], 1)
            self.assertIsNone(run["ended_ms"])
        bot = await self.first_recorded_target()
        self.assertEqual(len(bot["history"]), 1)
        (await self.client.post(stop, json=CONFIRMATION)).raise_for_status()
        replay = (await self.client.post(start, json=START)).raise_for_status().json()
        self.assertEqual(replay["ended_ms"], 221 * MINUTE)

    async def test_unavailable_storage_before_start_does_not_reserve_an_execution_id(self):
        with patch.object(self, "upstream_response", return_value=httpx.Response(503)):
            result = await self.client.post(self.path + "/stop", json=CONFIRMATION)
            self.assertEqual(result.status_code, 503)
        (await self.client.post(self.path + "/start", json=START)).raise_for_status()
        await self.first_recorded_target()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_confirmed_stop_suppresses_a_delayed_start_response(self):
        upstream = self.upstream_response

        async def stop_after_commit(request):
            result = await upstream(request)
            if request.url.path == self.path + "/start":
                stopped = await self.client.post(self.path + "/stop", json=CONFIRMATION)
                self.assertEqual(stopped.raise_for_status().json()["ended_ms"], 221 * MINUTE)
            return result

        with patch.object(self, "upstream_response", stop_after_commit):
            (await self.client.post(self.path + "/start", json=START)).raise_for_status()
        replay = (await self.client.post(self.path + "/start", json=START)).raise_for_status()
        self.assertEqual(replay.json()["ended_ms"], 221 * MINUTE)
        fresh = await self.client.post(self.path + "/start", json=dict(request_id=str(uuid4())))
        self.assertEqual(fresh.raise_for_status().json()["execution_id"], 2)
        await self.first_recorded_target()
        (await self.client.post(self.path + "/stop", json=dict(execution_id=2))).raise_for_status()

    async def test_unattended_targets_at_next_open_and_stop(self):
        start = self.path + "/start"
        self.account["permission"] = "Monitoring only"
        self.assertEqual((await self.client.post(start, json=START)).status_code, 403)
        self.account["permission"] = "Trading"
        self.config["strategy_version"] = 1
        self.assertEqual((await self.client.post(start, json=START)).status_code, 409)
        self.config["strategy_version"] = 2
        for _ in range(2):
            (await self.client.post(start, json=START)).raise_for_status()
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

    async def test_macd_demo_follows_batch_crosses_and_exits_on_a_hold(self):
        await self.replay_macd("long_and_short")

    async def test_macd_direction_blocks_entry_but_preserves_the_close(self):
        await self.replay_macd("long_only")

    async def test_macd_recovers_scheduled_exit_on_hold_before_position_readback(self):
        await self.replay_macd("long_and_short", gap_end=585)

    async def test_macd_exit_on_first_hold_after_recovery_while_awaiting_fill(self):
        await self.replay_macd("long_and_short", gap_end=580)

    async def recover_macd(self, gap_end, close):
        for i in range(531, gap_end - 4):
            await self.events.put([(str(i) + "-0", candle(i))])
        self.clock.time_ns.return_value = (close * MINUTE + 200) * 1_000_000
        await self.candle_gap(gap_end)
        if gap_end == close:
            return
        for i in range(gap_end + 1, close + 2):
            await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: self.events.empty())

    async def replay_macd(self, directions, *, gap_end=None):
        import pandas as pd
        from domain.enums import StrategySignal
        from strategies.examples.macd_ema import build_macd_ema_strategy
        from strategy_engine.indicators import build_feature_frame
        from strategy_engine.order_bars import feature_matrix

        prices = [100] * 100 + [90] * 5 + [101] * 10 + [110] * 5 + [99] * 10
        prices += [110] * 4 + [108] * 10
        self.enterContext(patch.object(sys.modules[__name__], "PRICES", prices))
        parameters = dict(fast_window=8, slow_window=21, signal_window=5, ema_window=100)
        strategy = build_macd_ema_strategy(**parameters)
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
                for i, p in enumerate(prices)
            ]
        )
        frame = build_feature_frame(bars=bars, strategy=strategy, timeframe="M5")
        batch = strategy.decision_model(feature_matrix(frame, "BTCUSD"))
        crosses = [
            (i + 1, StrategySignal(value))
            for i, value in enumerate(batch.signals_by_symbol["BTCUSD"])
            if value
        ]
        self.assertEqual(
            crosses,
            [
                (101, StrategySignal.CLOSE_LONG),  # Signal below zero rules out short.
                (106, StrategySignal.LONG),
                (121, StrategySignal.SHORT),
                (131, StrategySignal.LONG),
                (139, StrategySignal.CLOSE_LONG),  # Above EMA rules out short.
            ],
        )
        self.config.update(
            strategy_id="macd_ema",
            strategy_version=4,
            parameters=parameters,
            execution=dict(
                allowed_directions=directions,
                sizing=dict(mode="units", value="0.05", leverage="1"),
                stop_loss=dict(mode="none"),
                take_profit=dict(mode="none"),
                daily_schedule=dict(
                    entry_start_minute_utc=530, last_entry_minute_utc=580, exit_minute_utc=583
                ),
            ),
        )
        restricted = directions == "long_only"
        if restricted:
            self.config["execution"]["daily_schedule"] = None
        self.history_end = 499
        self.clock.time_ns.return_value = 530 * MINUTE * 1_000_000
        self.started_ms = 499 * MINUTE + 10
        self.redis.hgetall.return_value.update(
            current=json.dumps(candle(499)), previous=json.dumps(candle(498))
        )
        self.sent, self.fills, self.intents = [], [], []
        self.entry_result = None
        self.facts = asyncio.Queue()
        confirmation = dict(START, demo_orders=True)
        (await self.client.post(self.path + "/start", json=confirmation)).raise_for_status()
        for i in range(500, 531):
            await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: self.sent)
        self.assertEqual(self.sent[0]["boundary_ms"], 530 * MINUTE)
        fill = dict(
            kind="deal",
            instrumentId="7",
            id="55",
            orderId="10",
            positionId="35",
            quantity="0.05",
            side="BUY",
            price="101.20",
            time=str(530 * MINUTE + 120),
        )
        row = dict(
            kind="position",
            instrumentId="7",
            id="35",
            side="BUY",
            price="101.20",
            quantity="0.05",
            time=fill["time"],
        )
        close = 605 if restricted else 585
        if gap_end:
            await self.recover_macd(gap_end, close)
            await self.facts.put([fill])
            await self.wait_for_demo(lambda: self.fills)
            self.assertEqual(len(self.sent), 1)
            await self.facts.put([row])
        else:
            await self.facts.put([row, fill])
            await self.wait_for_demo(lambda: self.fills)
            for i in range(531, close + 1):
                await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        self.assertEqual(self.intents[1]["boundary_ms"], close * MINUTE)
        self.assertEqual(self.sent[1]["boundary_ms"], close * MINUTE + (200 if gap_end else 0))
        await self.facts.put(
            [
                dict(fill, id="56", side="SELL", orderId="11", time=str(close * MINUTE + 10)),
                dict(kind="removePosition", id="35", time=str(close * MINUTE + 10)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        if restricted:
            bot = (await self.client.get("/bots/demo/42")).json()[0]
            self.assertEqual(bot["reason"], "Short entries disabled")
            self.assertEqual(bot["targets"][-1], dict(boundary_ms=605 * MINUTE, target=0))
            self.assertEqual(len(self.sent), 2)
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            return
        for i in range(close + 1, 696):
            await self.events.put([(str(i) + "-0", candle(i))])
        async with asyncio.timeout(5):
            while True:
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if len(bot["targets"]) >= len(crosses):
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(
            bot["targets"],
            [
                dict(boundary_ms=i * 5 * MINUTE, target=0 if s == StrategySignal.CLOSE_LONG else s)
                for i, s in crosses
            ],
        )
        self.assertEqual(bot["reason"], "Outside the UTC entry window")
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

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

    async def test_recovered_rsi_open_short_keeps_the_existing_long(self):
        await self.replay_rsi(protective_exit=False, gap=True)

    async def cross_rsi_threshold(self, gap):
        self.clock.time_ns.return_value = 215 * MINUTE * 1_000_000
        if gap:
            await self.candle_gap(215)
        else:
            for i in range(156, 216):
                await self.events.put([(str(i) + "-0", candle(i))])

    async def replay_rsi(self, protective_exit, gap=False):
        self.clock.time_ns.return_value = 155 * MINUTE * 1_000_000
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
        confirmation = dict(START, demo_orders=True)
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
        await self.cross_rsi_threshold(gap)
        if protective_exit:
            await self.wait_for_demo(lambda: len(self.sent) == 2)
            sell = self.sent[1]
            self.assertEqual(
                (sell["side"], sell["quantity"], sell["boundary_ms"]),
                ("SELL", "0.05", 215 * MINUTE),
            )
            self.assertEqual((sell["stop_distance"], sell["target_distance"]), ("1.49", "2.98"))
        elif not gap:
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

    async def test_daily_limit_preserves_only_the_remaining_close_on_reversal(self):
        self.config["execution"]["max_entries_per_day"] = 1
        await self.replay_demo(full_close=False)

    async def test_entry_budget_counts_only_distinct_opening_deals_on_the_fill_day(self):
        self.config["execution"]["max_entries_per_day"] = 3
        self.history.append(
            dict(
                execution_id=len(self.history) + 2,
                request_id=str(uuid4()),
                ended_ms=100 * MINUTE,
                trades=[
                    dict(status="cancelled", fills=[]),
                    dict(close_id="45", fills=[dict(deal_id="1", time=1)]),
                    dict(fills=[dict(deal_id="2", time=-1)]),
                    dict(fills=[dict(deal_id="3", time=2), dict(deal_id="3", time=2)]),
                ],
            )
        )
        await self.replay_demo(full_close=False)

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

    async def test_sizes_each_entry_from_its_own_valuation(self):
        await self.replay_demo(full_close=False, mode="equity_exposure")
        self.assertEqual(self.intents[0]["equity"], "42")
        self.assertEqual(self.intents[0]["valuation_ms"], 149 * MINUTE)
        self.assertEqual(self.intents[0]["currency"], "USD")
        self.assertNotIn("equity", self.intents[1])
        self.assertEqual(self.intents[2]["equity"], "50")

    async def replay_demo(
        self, full_close, entry_result=None, missed_close=False, refusal=None, mode="units"
    ):
        self.refusal = refusal
        self.missed_close = missed_close
        self.entry_result = entry_result
        self.config["execution"].update(
            allowed_directions="long_and_short",
            sizing=dict(mode=mode, value="0.05" if mode == "units" else "12", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        self.intents = []
        self.sent = []
        self.fills = []
        self.facts = asyncio.Queue()
        start = self.path + "/start"
        confirmation = dict(START, demo_orders=True)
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
            with patch("live_trading.accounts.workspace.time") as clock:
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
            equity="50",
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
        if self.config["execution"].get("max_entries_per_day") == 1:
            await self.wait_for_demo(lambda: len(self.fills) == 2)
            bot = (await self.client.get("/bots/demo/42")).json()[0]
            self.assertEqual(bot["reason"], "Daily entry limit reached")
            self.assertEqual(len(self.sent), 2)
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            return
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2]["side"], "SELL")
        self.assertEqual(self.sent[2]["quantity"], "0.05" if mode == "units" else "0.06")
        self.assertEqual(
            [i["boundary_ms"] for i in self.intents], [150 * MINUTE, 220 * MINUTE, 220 * MINUTE]
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def wait_for_demo(self, predicate):
        async with asyncio.timeout(4):
            while not predicate():
                await asyncio.sleep(0.01)

    async def next_crossover(self):
        self.clock.time_ns.return_value = 220 * MINUTE * 1_000_000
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
                for i, p in enumerate(PRICES[:51])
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
        (await self.client.post(self.path + "/start", json=START)).raise_for_status()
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

    async def test_crash_replays_original_command_after_position_opened_and_closed(self):
        command = str(uuid4())
        trade = dict(
            command_id=command,
            side="BUY",
            status="unknown",
            quantity="0.05",
            boundary_ms=150 * MINUTE,
            fills=[],
        )
        self.history.append(
            dict(**CONFIRMATION, **START, started_ms=self.started_ms, ended_ms=None, trades=[trade])
        )
        deal = dict(
            time=150 * MINUTE,
            instrumentId="7",
            id="55",
            symbol="BTCUSD",
            positionId="35",
            side="BUY",
            price="101.20",
            quantity="0.05",
            orderId="10",
        )
        self.account.update(
            time=151 * MINUTE,
            orderHistory=[
                dict(
                    id="10",
                    clientOrderId=command,
                    side="BUY",
                    instrumentId="7",
                    status="ORDER_STATUS_FILLED",
                    quantity="0",
                    executedQuantity="0.05",
                )
            ],
            deals=[dict(deal, id="56", side="SELL", orderId="11"), deal, deal],
        )
        self.sent, self.fills = [], []
        async with self.app.router.lifespan_context(self.app):
            self.assertEqual(self.history[0]["end_reason"], "Service restart")
            await self.wait_for_demo(lambda: self.fills)
            self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
            old = (await self.client.post(self.path + "/start", json=START)).json()
            self.assertIsNotNone(old["ended_ms"])
            self.assertEqual(self.sent, [])

    async def test_restart_observes_corrections_from_earlier_runs_during_a_fresh_start(self):
        await self.check_restart_corrections()

    async def test_netted_restart_hands_off_late_fill_from_an_earlier_run(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        bot = await self.check_restart_corrections()
        self.assertIn("Manual", bot["reason"])

    async def check_restart_corrections(self):
        self.sent, self.fills, self.attribution = [], [], {}
        first, second = str(uuid4()), str(uuid4())
        trade = dict(side="BUY", quantity="0.05", boundary_ms=150 * MINUTE)
        saved = dict(
            price="101.20",
            time=150 * MINUTE,
            order_id="21",
            position_id="36",
            quantity="0.03",
            deal_id="56",
        )
        for command in (
            dict(trade, command_id=first, order_id="20", status="rejected", fills=[]),
            dict(trade, command_id=second, order_id="21", status="partially filled", fills=[saved]),
        ):
            self.history.append(
                dict(
                    execution_id=len(self.history) + 2,
                    request_id=str(uuid4()),
                    started_ms=self.started_ms,
                    ended_ms=151 * MINUTE,
                    trades=[command],
                )
            )
        row = dict(time=150 * MINUTE, side="BUY", price="101.20", instrumentId="7", symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="20", quantity="0.05")
        order = dict(row, status="ORDER_STATUS_FILLED", quantity="0", executedQuantity="0.05")
        self.account.update(time=152 * MINUTE, deals=[deal], orderHistory=[dict(order, id="20")])
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.fills)
            self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
            await self.open_demo()
            self.account.update(
                time=154 * MINUTE,
                positions=[dict(row, id="36", quantity="0.05")],
                positionUpdates={"36": 154 * MINUTE},
                orderHistory=[dict(order, id="20"), dict(order, id="21")],
                deals=[deal, dict(deal, id="57", positionId="36", orderId="21", quantity="0.02")],
            )
            for _ in range(2):
                response = await self.client.get(
                    "/account?refresh=true&environment=demo&account_id=42"
                )
                response.raise_for_status()
            await self.wait_for_demo(lambda: self.fills)
            self.assertEqual([fill["deal_id"] for fill in self.fills], ["57"])
            self.assertEqual(
                self.attribution,
                {
                    "55": self.path + "/commands/" + first,
                    "57": self.path + "/commands/" + second,
                },
            )
            bot = (await self.client.get("/bots/demo/42")).json()[0]
            self.assertEqual(bot["managed_positions"], [])
            self.assertEqual(len(self.sent), 1)
            return bot

    async def test_shutdown_stops_active_run(self):
        async with self.app.router.lifespan_context(self.app):
            (await self.client.post(self.path + "/start", json=START)).raise_for_status()
        self.assertEqual(self.history[0]["end_reason"], "Service shutdown")

    async def test_shutdown_releases_unsent_close_before_storage_disconnects(self):
        async with self.app.router.lifespan_context(self.app):
            await self.block_gap_close(
                httpx.Response(
                    503, headers={"X-Broker-Dispatch": "not-sent"}, json=dict(detail="Unavailable")
                )
            )
            self.slow_storage = True
        self.assertEqual(self.history[0]["end_reason"], "Service shutdown")
        self.assertEqual(len(self.rejections), 1)
        self.assertEqual(len(self.sent), 1)

    async def test_shutdown_saves_late_order_id_without_waiting_for_a_fill(self):
        self.delayed = asyncio.Event()
        self.saved = []
        async with asyncio.timeout(6):
            async with self.app.router.lifespan_context(self.app):
                await self.open_demo()
                (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
                asyncio.get_running_loop().call_later(0.025, self.delayed.set)
        self.assertIn(dict(status="pending", order_id="10"), self.saved)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.fills, [])

    async def test_strategy_quantity_reaches_intent_and_demo_order(self):
        file, reload = self.archive("sma_crossover")
        file.write_text(
            file.read_text()
            .replace("provides=()", 'provides=("sizing",)')
            .replace("BarStrategyModel(", "BarStrategyModel(target_quantity=0.17,")
        )
        self.assertEqual(reload(), [])
        draft = Draft.model_validate(
            dict(
                name="Sized",
                instrument_id="7",
                timeframe="M5",
                strategy_id="mine",
                strategy_version=2,
                parameters=self.config["parameters"],
                execution=dict(
                    allowed_directions="long_only",
                    sizing=dict(mode="strategy", leverage="1"),
                    stop_loss=dict(mode="none"),
                    take_profit=dict(mode="none"),
                ),
            )
        )
        self.config = draft.resolve("BTCUSD")["configuration"]
        self.intents, self.sent = [], []
        self.entry_result = None
        self.facts = asyncio.Queue()
        request = dict(START, demo_orders=True)
        (await self.client.post(self.path + "/start", json=request)).raise_for_status()
        await self.events.put([("150-0", candle(150))])
        await self.wait_for_demo(lambda: self.sent)
        self.assertEqual(self.intents[0]["quantity"], "0.17")
        self.assertEqual(self.sent[0]["quantity"], "0.17")

    async def open_demo(self, stop=None):
        self.config["execution"].update(
            allowed_directions="long_and_short",
            sizing=dict(mode="units", value="0.05", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        if stop:
            self.config["execution"]["stop_loss"] = dict(mode="distance", value=stop)
        self.intents, self.sent, self.fills = [], [], []
        self.entry_result = None
        self.facts = asyncio.Queue()
        request = dict(START, demo_orders=True)
        (await self.client.post(self.path + "/start", json=request)).raise_for_status()
        await self.events.put([("150-0", candle(150))])
        await self.wait_for_demo(lambda: self.sent)
        self.row = dict(
            instrumentId="7",
            id="35",
            side="BUY",
            quantity="0.05",
            price="101.20",
            time=str(150 * MINUTE),
        )
        self.fill = dict(self.row, kind="deal", id="55", orderId="10", positionId="35")

    async def recover_during_balance_updates(self):
        self.account.update(
            time=151 * MINUTE,
            positions=[dict(self.row, time=150 * MINUTE, symbol="BTCUSD")],
            deals=[dict(self.fill, time=150 * MINUTE, symbol="BTCUSD")],
        )
        loop = asyncio.get_running_loop()
        now = loop.time
        elapsed = 0
        self.enterContext(patch.object(loop, "slow_callback_duration", 2))
        with patch.object(loop, "time", lambda: now() + elapsed):
            for elapsed in range(1, 13):
                await self.facts.put(
                    [dict(kind="balance", balance=str(42 + elapsed), version=str(elapsed))]
                )
                await asyncio.sleep(0.01)
            await self.wait_for_demo(lambda: self.fills)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(len(self.sent), 1)

    async def test_busy_account_recovers_missing_fill(self):
        await self.open_demo()
        await self.recover_during_balance_updates()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_busy_account_recovers_missing_fill_after_stop(self):
        await self.open_demo()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.recover_during_balance_updates()

    async def test_late_result_after_stop_retries_storage_without_resending_order(self):
        self.delayed = asyncio.Event()
        self.saved = []
        await self.open_demo()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.facts.put([self.fill, self.fill, dict(self.row, kind="position")])
        self.delayed.set()
        await self.wait_for_demo(lambda: self.fills)
        self.assertIn(dict(status="pending", order_id="10"), self.saved)
        self.assertEqual(len(self.fills), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNotNone(self.history[0]["ended_ms"])

    async def test_conflicting_stream_fills_require_explicit_history_before_gap_close(self):
        await self.open_demo()
        await self.candle_gap(230)
        position = dict(self.row, kind="position", time=str(231 * MINUTE))
        await self.facts.put([self.fill, dict(self.fill, orderId="11", quantity="0.02"), position])
        await self.wait_for_demo(
            lambda: any(
                call.args[1].get("kind") == "position" for call in self.redis.xadd.await_args_list
            )
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        self.account.update(time=232 * MINUTE, positions=[row])
        self.account["positionUpdates"] = {"35": 231 * MINUTE}
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.fills, [])
        self.assertEqual(len(self.sent), 1)
        self.account["deals"] = [dict(row, id="55", positionId="35", orderId="10")]
        replay = self.redis.xrange.return_value
        replay.append(("11-0", dict(self.fill, price="102")))
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.fills, [])
        self.assertEqual(len(self.sent), 1)
        replay[-1] = ("12-0", dict(self.fill, price="101.2", commission="1"))
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_lost_fill_ack_with_replaced_deal(self):
        await self.recover_lost_fill(replace=True)

    async def test_lost_fill_ack_with_missing_deal_and_zero_fill_cancellation(self):
        await self.recover_lost_fill(replace=False)

    async def recover_lost_fill(self, replace):
        await self.open_demo()
        await self.candle_gap(230)
        self.lose_fill_response = True
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="10")
        self.account.update(time=231 * MINUTE, positions=[row, dict(row, id="99")], deals=[deal])
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        if replace:
            self.account["deals"] = [dict(deal, positionId="99")]
        else:
            cancelled = dict(row, id="10", status="ORDER_STATUS_CANCELLED", executedQuantity="0")
            self.account.update(time=12000 * MINUTE, deals=[], orderHistory=[cancelled])
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        self.assertEqual(self.fills[1], self.fills[0])
        self.account.update(time=12000 * MINUTE, deals=[], orderHistory=[])
        (await self.client.get(refresh)).raise_for_status()
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.sent), 1)
        for change in (
            dict(price="102"),
            dict(quantity="0.03"),
            dict(time=151 * MINUTE),
        ):
            self.account.update(deals=[dict(deal, **change)], orderHistory=[])
            (await self.client.get(refresh)).raise_for_status()
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.sent), 1)
        self.account["deals"] = [deal]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        self.assertEqual(len(self.fills), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_repeated_history_cannot_replace_the_fill_that_established_ownership(self):
        await self.open_demo()
        await self.facts.put([self.fill, dict(self.row, kind="position")])
        await self.wait_for_demo(lambda: self.fills)
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="10")
        self.account.update(
            time=151 * MINUTE,
            positions=[row],
            positionUpdates={"35": 150 * MINUTE},
            deals=[dict(deal, orderId="11")],
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        for _ in range(2):
            (await self.client.get(refresh)).raise_for_status()
        await self.candle_gap(230)
        self.assertEqual(len(self.sent), 1)
        self.account["deals"] = [deal]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_saved_entry_still_requires_consistent_order_and_total_before_gap_close(self):
        await self.open_demo()
        await self.facts.put([self.fill, dict(self.row, kind="position")])
        await self.wait_for_demo(lambda: self.fills)
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        client = self.sent[0]["command_id"]
        deal = dict(row, id="55", positionId="35", orderId="10", clientOrderId=client)
        order = dict(row, id="10", clientOrderId=client)
        rejected = dict(order, status="ORDER_STATUS_REJECTED", executedQuantity="0")
        extra = dict(deal, id="56", quantity="0.03")
        self.account.update(
            time=151 * MINUTE,
            positions=[row],
            positionUpdates={"35": 150 * MINUTE},
            deals=[deal],
            orders=[dict(order, id="11")],
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        await self.candle_gap(230)
        self.assertEqual(len(self.sent), 1)
        for changes in (
            dict(orders=[order], orderUpdates={"10": 151 * MINUTE}),
            dict(orders=[], orderHistory=[rejected]),
            dict(orderHistory=[], deals=[deal, extra]),
        ):
            self.account.update(changes)
            (await self.client.get(refresh)).raise_for_status()
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.sent), 1)
        self.account["deals"] = [deal, dict(extra, orderId="99", clientOrderId=None)]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_corrected_cancellation_restores_partial_entry(self):
        self.terminal = []
        await self.correct_cancellation("0.03", "0.02", "ORDER_STATUS_CANCELLED")
        self.assertEqual(self.terminal, [dict(order_id="10", executed_quantity="0.03")])

    async def test_corrected_cancellation_restores_full_entry(self):
        await self.correct_cancellation("0.05", "0", "ORDER_STATUS_FILLED")

    async def test_correction_can_complete_a_previously_settled_partial_entry(self):
        self.terminal = []
        await self.correct_cancellation("0.03", "0.02", "ORDER_STATUS_CANCELLED", complete=True)

    async def test_stopped_entry_keeps_both_corrections_without_managing_position(self):
        self.terminal = []
        await self.correct_cancellation(
            "0.03", "0.02", "ORDER_STATUS_CANCELLED", complete=True, stop=True
        )

    async def correct_cancellation(self, executed, remainder, status, complete=False, stop=False):
        self.rejections = []
        await self.open_demo()
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        order = dict(
            row,
            id="10",
            clientOrderId=self.sent[0]["command_id"],
            status="ORDER_STATUS_CANCELLED",
            executedQuantity="0",
        )
        self.account.update(time=151 * MINUTE, orderHistory=[order])
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.rejections)
        if stop:
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        row.update(quantity=executed)
        deal = dict(row, id="55", positionId="35", orderId="10")
        self.account.update(
            time=152 * MINUTE,
            positions=[row],
            positionUpdates={"35": 150 * MINUTE},
            deals=[deal],
        )
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.fills, [])
        order.update(status=status, quantity=remainder, executedQuantity=executed)
        for _ in range(2):
            (await self.client.get(refresh)).raise_for_status()
        expected = ["55"]
        if complete:
            await self.wait_for_demo(lambda: self.terminal)
            del self.terminal
            executed = "0.05"
            expected.append("56")
            row.update(quantity=executed)
            order.update(status="ORDER_STATUS_FILLED", quantity="0", executedQuantity=executed)
            self.account.update(
                time=153 * MINUTE,
                positionUpdates={"35": 153 * MINUTE},
                deals=[deal, dict(deal, id="56", quantity="0.02")],
            )
            (await self.client.get(refresh)).raise_for_status()
        if stop:
            await self.wait_for_demo(lambda: len(self.fills) >= 2)
            (await self.client.get(refresh)).raise_for_status()
            bot = (await self.client.get("/bots/demo/42")).json()[0]
            self.assertIsNotNone(bot["history"][0]["ended_ms"])
            self.assertFalse(bot.get("managed_positions"))
            self.assertEqual([fill["deal_id"] for fill in self.fills], expected)
            self.assertEqual(len(self.sent), 1)
            return
        await self.next_crossover()
        self.assertEqual((self.sent[1]["close_id"], self.sent[1]["quantity"]), ("35", executed))
        self.assertEqual([fill["deal_id"] for fill in self.fills], expected)
        self.assertEqual(len(self.rejections), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_order_removal_cannot_confirm_disputed_cancellation(self):
        self.rejections = []
        await self.open_demo()
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        order = dict(row, id="10", status="ORDER_STATUS_CANCELLED", executedQuantity="0")
        self.account.update(time=151 * MINUTE, orders=[order], orderHistory=[order])
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.rejections, [])
        self.redis.xrange.return_value.append(
            ("11-0", dict(kind="removeOrder", id="10", time=str(152 * MINUTE)))
        )
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.rejections, [])
        order.update(status="ORDER_STATUS_FILLED", quantity="0", executedQuantity="0.05")
        self.account.update(
            time=153 * MINUTE,
            orders=[],
            positions=[row],
            deals=[dict(row, id="55", positionId="35", orderId="10")],
        )
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(len(self.sent), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_disputed_full_execution_holds_recovered_close_until_history_agrees(self):
        await self.open_demo()
        await self.candle_gap(230)
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        order = dict(
            row,
            id="10",
            clientOrderId=self.sent[0]["command_id"],
            status="ORDER_STATUS_FILLED",
            executedQuantity="0.05",
            quantity="0",
        )
        self.account.update(
            time=231 * MINUTE,
            positions=[row],
            deals=[dict(row, id="55", positionId="35", orderId="10")],
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        for conflict in (
            dict(executedQuantity="0.10"),
            dict(executedQuantity="0.04", quantity="0.01"),
            dict(quantity="0.01"),
            dict(quantity=None),
            dict(status="ORDER_STATUS_ACCEPTED"),
            dict(status="ORDER_STATUS_CANCELLED"),
            dict(status="ORDER_STATUS_REJECTED"),
            dict(status="unexpected"),
            dict(time=149 * MINUTE),
        ):
            with self.subTest(conflict=conflict):
                self.account["orderHistory"] = [dict(order, **conflict)]
                (await self.client.get(refresh)).raise_for_status()
                self.assertEqual(self.fills, [])
                self.assertEqual(len(self.sent), 1)
        self.account["orderHistory"] = [order]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_reversal_waits_for_consistent_entry_and_close_evidence(self):
        await self.open_demo()
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="10")
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        self.account.update(time=151 * MINUTE, deals=[deal])
        for conflict in (dict(side="SELL"), dict(instrumentId="8"), dict(quantity="0.06")):
            with self.subTest(position=conflict):
                self.account["positions"] = [dict(row, **conflict)]
                (await self.client.get(refresh)).raise_for_status()
                self.assertEqual(self.fills, [])
        self.account["positions"] = [row]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        await self.next_crossover()
        close = dict(deal, orderId="11", id="56", side="SELL", time=220 * MINUTE)
        self.account.update(time=221 * MINUTE, deals=[close, deal])
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(len(self.fills), 1)
        self.account["positions"] = []
        for conflict in (
            dict(time=219 * MINUTE),
            dict(positionId="36"),
            dict(side="BUY"),
            dict(clientOrderId="another"),
            dict(price="0"),
        ):
            with self.subTest(close=conflict):
                self.account["deals"] = [dict(close, **conflict), deal]
                (await self.client.get(refresh)).raise_for_status()
                self.assertEqual(len(self.fills), 1)
                self.assertEqual(len(self.sent), 2)
        self.account["deals"] = [close, deal]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55", "56"])
        self.assertEqual([order["close_id"] for order in self.sent], [None, "35", None])
        self.assertEqual(self.sent[2]["side"], "SELL")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_conflicting_order_and_deal_identities_wait_for_unique_readback(self):
        await self.open_demo()
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        client = self.sent[0]["command_id"]
        deal = dict(row, id="55", positionId="35", orderId="10", clientOrderId=client)
        self.account.update(time=151 * MINUTE, positions=[row], deals=[deal])
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        self.account["orders"] = [dict(row, id="11", clientOrderId=client)]
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.fills, [])
        self.account["orders"] = []
        self.account["deals"] = [dict(deal, quantity="0.02"), deal]
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.fills, [])
        self.account["deals"] = [deal, deal]
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
        self.assertEqual(len(self.sent), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_terminal_partial_releases_only_confirmed_volume_for_recovery(self):
        self.terminal = []
        await self.open_demo()
        row = dict(self.row, quantity="0.03", time=150 * MINUTE, symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="10")
        await self.facts.put([dict(self.fill, quantity="0.03")])
        await self.wait_for_demo(lambda: self.fills)
        await self.candle_gap(230)
        order = dict(
            id="10",
            side="BUY",
            instrumentId="7",
            positionId="35",
            status="ORDER_STATUS_CANCELLED",
            executedQuantity="0.04",
            quantity="0.01",
        )
        self.account.update(
            time=231 * MINUTE,
            positions=[row],
            positionUpdates={"35": 150 * MINUTE},
            deals=[deal, deal],
            orderHistory=[order],
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.terminal, [])
        self.assertEqual(len(self.sent), 1)
        order.update(executedQuantity="0.03", quantity="0.02")
        self.account.update(
            orders=[dict(row, id="10", quantity="0.02")], orderUpdates={"10": 150 * MINUTE}
        )
        (await self.client.get(refresh)).raise_for_status()
        self.assertEqual(self.terminal, [])
        self.assertEqual(len(self.sent), 1)
        self.account.update(time=232 * MINUTE, orders=[dict(row, id="11")])
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.terminal, [dict(order_id="10", executed_quantity="0.03")])
        self.assertEqual(len(self.fills), 1)
        self.assertEqual((self.sent[1]["close_id"], self.sent[1]["quantity"]), ("35", "0.03"))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_gap_waits_for_position_after_unprotected_fill(self):
        await self.open_demo()
        await self.candle_gap(230)
        await self.facts.put([self.fill])
        await self.wait_for_demo(lambda: self.fills)
        bot = (await self.client.get("/bots/demo/42")).json()[0]
        self.assertIn("Waiting for broker position", bot["reason"])
        wrong = dict(self.row, kind="position", instrumentId="8", time=str(231 * MINUTE))
        await self.facts.put([wrong])
        await self.wait_for_demo(
            lambda: any(
                c.args[1].get("instrumentId") == "8" for c in self.redis.xadd.await_args_list
            )
        )
        self.assertEqual(len(self.sent), 1)
        await self.facts.put([dict(self.row, kind="position", time=str(232 * MINUTE))])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def candle_gap(self, end):
        self.history_end = end
        self.redis.hgetall.return_value.update(
            current=json.dumps(candle(end)),
            previous=json.dumps(candle(end - 1)),
            cursor=f"{end}-0",
            continuity=f"session-{end}",
        )
        await self.events.put([(f"{end - 1}-0", {"event": "interrupted"})])
        async with asyncio.timeout(7):
            while True:
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                self.assertIsNone(bot["history"][0]["ended_ms"])
                if "continuous feed" in bot["reason"]:
                    break
                await asyncio.sleep(0.05)
            while True:
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if "continuous feed" not in bot["reason"]:
                    return bot
                await asyncio.sleep(0.05)

    async def test_gap_closes_only_remaining_exposure_without_opening_expired_reversal(self):
        await self.open_demo()
        await self.facts.put([self.fill, dict(self.row, kind="position", quantity="0.03")])
        await self.wait_for_demo(lambda: self.fills)
        await self.candle_gap(230)
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        self.assertEqual(self.sent[1]["quantity"], "0.03")
        await self.facts.put(
            [
                dict(
                    self.fill,
                    side="SELL",
                    orderId="11",
                    id="56",
                    quantity="0.03",
                    time=str(230 * MINUTE),
                ),
                dict(kind="removePosition", id="35", time=str(230 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        await self.candle_gap(310)
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def refresh_during_reversal(self, remaining="0.05"):
        await self.open_demo()
        row = dict(self.row, time=150 * MINUTE, symbol="BTCUSD")
        deal = dict(row, id="55", positionId="35", orderId="10")
        self.account.update(time=151 * MINUTE, positions=[row], deals=[deal])
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        self.release_close = asyncio.Event()
        self.rejections = []
        for i in range(151, 221):
            await self.events.put([(str(i) + "-0", candle(i))])
        await self.wait_for_demo(lambda: len(self.intents) == 2)
        self.account.update(time=221 * MINUTE, positions=[dict(row, quantity=remaining)])
        (await self.client.get(refresh)).raise_for_status()

    async def test_refresh_keeps_the_close_and_expires_the_reversal_entry(self):
        await self.refresh_during_reversal()
        self.release_close.set()
        await self.wait_for_demo(lambda: self.rejections or len(self.sent) == 2)
        self.assertEqual(self.rejections, [])
        self.assertEqual(self.sent[1]["command_id"], self.intents[1]["command_id"])
        self.assertEqual(self.sent[1]["close_id"], "35")
        await self.facts.put(
            [
                dict(self.fill, side="SELL", orderId="11", id="56", time=str(222 * MINUTE)),
                dict(kind="removePosition", id="35", time=str(222 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        await self.candle_gap(230)
        self.assertEqual((len(self.intents), len(self.sent)), (2, 2))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_refresh_resizes_reversal_to_remaining_exposure(self):
        await self.refresh_during_reversal("0.03")
        self.release_close.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        close = self.sent[1]
        self.assertEqual((close["close_id"], close["quantity"]), ("35", "0.03"))
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        self.assertEqual(
            self.intents[2], dict(self.intents[1], quantity="0.03", reserved_quantity="0.05")
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_matching_target_cancels_reversal_during_refresh(self):
        await self.refresh_during_reversal()
        await self.candle_gap(310)
        self.release_close.set()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual(len(self.sent), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_stop_cancels_reversal_during_refresh(self):
        await self.refresh_during_reversal()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        self.release_close.set()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual(len(self.sent), 1)

    async def reserve_close_during_gap(self):
        await self.open_demo()
        await self.facts.put([self.fill, dict(self.row, kind="position")])
        await self.wait_for_demo(lambda: self.fills)
        self.release_close = asyncio.Event()
        await self.candle_gap(230)
        await self.wait_for_demo(lambda: len(self.intents) == 2)

    async def block_gap_close(self, response):
        await self.reserve_close_during_gap()
        self.blocked_attempts, self.rejections = [], []
        self.blocked_close = response
        self.release_close.set()
        await self.wait_for_demo(lambda: self.blocked_attempts)

    async def test_stale_quote_preserves_close_through_hold_and_reduction(self):
        await self.block_gap_close(
            httpx.Response(409, json=dict(detail="Waiting for a fresh tradable quote"))
        )
        await self.candle_gap(235)
        self.assertEqual(self.rejections, [])
        self.assertEqual(len(self.sent), 1)
        self.release_close.clear()
        await self.facts.put(
            [dict(self.row, kind="position", quantity="0.03", time=str(236 * MINUTE))]
        )
        await self.wait_for_demo(lambda: len(self.intents) == 3)
        self.blocked_close = None
        self.release_close.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        close = self.sent[1]
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        self.assertEqual((close["close_id"], close["quantity"]), ("35", "0.03"))
        await self.candle_gap(240)
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_matching_target_cancels_close_while_quote_is_stale(self):
        await self.block_gap_close(
            httpx.Response(409, json=dict(detail="Waiting for a fresh tradable quote"))
        )
        self.assertEqual(self.rejections, [])
        await self.candle_gap(310)
        await self.wait_for_demo(lambda: self.rejections)
        self.blocked_close = None
        await self.candle_gap(315)
        self.assertEqual((len(self.intents), len(self.sent)), (2, 1))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_stop_cancels_close_when_broker_confirms_non_dispatch(self):
        await self.block_gap_close(
            httpx.Response(
                503, headers={"X-Broker-Dispatch": "not-sent"}, json=dict(detail="Unavailable")
            )
        )
        self.assertEqual(self.rejections, [])
        self.blocked_close = None
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual((len(self.intents), len(self.sent)), (2, 1))

    async def test_unknown_close_is_never_retried_after_broker_returns(self):
        await self.block_gap_close(httpx.Response(503, json=dict(detail="Unavailable")))
        self.blocked_close = None
        await self.candle_gap(235)
        await self.candle_gap(240)
        self.assertEqual(self.rejections, [])
        self.assertEqual((len(self.intents), len(self.sent)), (2, 1))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_broker_rejection_ends_the_recovered_close(self):
        await self.block_gap_close(httpx.Response(200, json=dict(status="rejected", reason="NO")))
        self.blocked_close = None
        await self.candle_gap(235)
        self.assertEqual(self.rejections, [dict(status="rejected", reason="NO")])
        self.assertEqual((len(self.intents), len(self.sent)), (2, 1))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_lost_close_reservation_rechecks_remaining_size_on_the_same_signal(self):
        await self.reserve_close_during_gap()
        self.lose_close_response = True
        self.release_close.set()
        await self.facts.put(
            [dict(self.row, kind="position", quantity="0.03", time=str(231 * MINUTE))]
        )
        await self.wait_for_demo(lambda: len(self.intents) >= 3)
        self.assertEqual(self.intents[2], self.intents[1])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        close = self.sent[1]
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        self.assertEqual((close["close_id"], close["quantity"]), ("35", "0.03"))
        await self.candle_gap(235)
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def interrupt_reserved_close(self, end):
        await self.reserve_close_during_gap()
        await self.candle_gap(end)
        self.release_close.set()

    async def reduce_reserved_close(self):
        await self.reserve_close_during_gap()
        self.release_resize = asyncio.Event()
        await self.facts.put(
            [dict(self.row, kind="position", quantity="0.03", time=str(231 * MINUTE))]
        )
        await self.candle_gap(235)
        self.release_close.set()
        await self.wait_for_demo(lambda: len(self.intents) == 3)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(
            self.intents[2], dict(self.intents[1], quantity="0.03", reserved_quantity="0.05")
        )

    async def test_hold_after_reduction_resizes_unsent_close(self):
        await self.reduce_reserved_close()
        self.release_resize.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        close = self.sent[1]
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        self.assertEqual((close["close_id"], close["quantity"]), ("35", "0.03"))
        await self.facts.put(
            [
                dict(
                    self.fill,
                    id="56",
                    side="SELL",
                    orderId="11",
                    quantity="0.03",
                    time=str(236 * MINUTE),
                ),
                dict(kind="removePosition", id="35", time=str(236 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        await self.candle_gap(240)
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_lost_resize_response_rechecks_a_second_reduction_before_dispatch(self):
        await self.reduce_reserved_close()
        self.lose_resize_response = True
        await self.facts.put(
            [dict(self.row, kind="position", quantity="0.01", time=str(236 * MINUTE))]
        )
        self.release_resize.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.intents[3], self.intents[2])
        self.assertEqual(
            self.intents[4], dict(self.intents[2], quantity="0.01", reserved_quantity="0.03")
        )
        self.assertEqual((self.sent[1]["close_id"], self.sent[1]["quantity"]), ("35", "0.01"))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_stop_while_resizing_cancels_unsent_close(self):
        await self.reduce_reserved_close()
        self.rejections = []
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        self.release_resize.set()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual(len(self.sent), 1)

    async def test_matching_target_while_resizing_cancels_unsent_close(self):
        await self.reduce_reserved_close()
        self.rejections = []
        await self.candle_gap(310)
        self.release_resize.set()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual(len(self.sent), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_hold_after_second_gap_preserves_unsent_close(self):
        await self.interrupt_reserved_close(235)
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        self.assertEqual(self.sent[1]["command_id"], self.intents[1]["command_id"])
        await self.candle_gap(240)
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_matching_target_after_second_gap_cancels_unsent_close(self):
        await self.interrupt_reserved_close(310)
        await self.candle_gap(315)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.intents), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_gap_keeps_the_position_when_target_matches_again(self):
        await self.open_demo()
        await self.facts.put([self.fill, dict(self.row, kind="position")])
        await self.wait_for_demo(lambda: self.fills)
        bot = await self.candle_gap(310)
        self.assertEqual(bot["managed_positions"], ["35"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(bot["history"][0]["execution_id"], CONFIRMATION["execution_id"])
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_unexpected_protection_holds_recovered_exposure_until_checked(self):
        await self.open_demo()
        self.account.update(
            time=151 * MINUTE,
            positions=[dict(self.row, time=150 * MINUTE, symbol="BTCUSD")],
            deals=[dict(self.fill, time=150 * MINUTE, symbol="BTCUSD")],
            protections={"35": dict(stopLoss="95", takeProfit=None)},
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        snapshot = (await self.client.get(refresh)).raise_for_status().json()
        self.assertFalse(snapshot["stale"])
        await self.wait_for_demo(lambda: self.fills)
        bot = (await self.client.get("/bots/demo/42")).json()[0]
        self.assertIn("protection", bot["reason"])
        await self.candle_gap(230)
        self.assertEqual(len(self.sent), 1)
        self.account.update(protections={"35": dict(stopLoss=None, takeProfit=None)})
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_only_newer_position_can_clear_snapshot_protection(self):
        await self.open_demo()
        self.account.update(
            time=151 * MINUTE,
            positions=[dict(self.row, stopLoss="95", time=150 * MINUTE, symbol="BTCUSD")],
            positionUpdates={"35": 151 * MINUTE},
            deals=[dict(self.fill, time=150 * MINUTE, symbol="BTCUSD")],
            protections={"35": dict(stopLoss="95", takeProfit=None)},
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        await self.facts.put([dict(self.row, kind="position")])
        await self.candle_gap(230)
        self.assertEqual(len(self.sent), 1)
        await self.facts.put([dict(self.row, kind="position", time=str(231 * MINUTE))])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["close_id"], "35")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    def pair_client(self, markets=None, response=None):
        self.markets = markets or [
            ("demo", "42", "BTCUSD", "7"),
            ("demo", "42", "ETHUSD", "8"),
            ("live", "23", "BTCUSD", "7"),
        ]
        tails = {}
        self.queues = {}
        self.bots = {}
        self.paths = []
        self.instruments = []
        for number, (env, account, symbol, instrument) in enumerate(self.markets, 1):
            key = f"candles:{account}:{symbol}:M1"
            self.queues[key] = asyncio.Queue()
            tails["chart-tail:" + key] = dict(
                self.redis.hgetall.return_value, environment=env, instrument=instrument
            )
            root = f"/bots/{env}/{account}"
            self.paths.append(f"{root}/{number}")
            self.bots.setdefault(root, []).append(
                dict(
                    id=number,
                    instrument_id=instrument,
                    environment=env,
                    account_id=account,
                    configuration=dict(self.config, symbol=symbol),
                    history=[],
                )
            )
            self.instruments.append(
                dict(
                    symbol_id=number,
                    source_type="broker",
                    broker_provider="ctrader",
                    broker_account_id=account,
                    broker_environment=env,
                    broker_symbol_id=int(instrument),
                    symbol=symbol,
                )
            )

        self.consumed = asyncio.Event()

        async def read(streams, **kwargs):
            key = next(iter(streams))
            if key.startswith("account-events") and key not in self.queues:
                await asyncio.Future()
            if streams.get("candles:23:BTCUSD:M1") == "220-0":
                self.consumed.set()
            return [(key, await self.queues[key].get())]

        self.redis.hgetall.side_effect = tails.__getitem__
        self.redis.xread.side_effect = read
        self.redis.get.side_effect = lambda key: "broker" if key.endswith(":session") else None
        self.permission = "Trading"
        self.slow = asyncio.Event()
        self.resume = asyncio.Event()

        supervisor = Supervisor(self.redis, self.redis, idle_seconds=0.03)
        self.addAsyncCleanup(supervisor.close)
        app = create_app(
            "http://broker",
            httpx.MockTransport(response or self.pair_response),
            supervisor,
            "http://db",
        )
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://live")
        self.addAsyncCleanup(client.aclose)
        return client

    async def pair_response(self, request):
        path = request.url.path
        if path == "/connections":
            result = [
                dict(
                    environment=env,
                    account_id=account,
                    broker_name="Example",
                    ready=True,
                    mode="hedged",
                    secret="mock-secret",
                )
                for env, account in dict.fromkeys((env, a) for env, a, _, _ in self.markets)
            ]
        elif path == "/symbols/":
            result = [
                dict(symbolId=i, symbolName=s)
                for _, a, s, i in self.markets
                if a == request.headers["X-Account-Id"]
            ]
        elif path == "/markets":
            result = self.instruments
        elif path.startswith("/candles/"):
            market = self.instruments[int(request.url.params["market_id"]) - 1]
            self.assertEqual(path, "/candles/" + market["symbol"])
            result = [
                dict(timestamp_ms=i * MINUTE, open=p, high=p, low=p, close=p, volume=1)
                for i in range(149)
                for p in (PRICES[i // 5],)
            ]
        elif path == "/accounts/live/23":
            result = dict(
                self.account, environment="live", accountId="23", permission=self.permission
            )
        elif path in self.bots:
            result = self.bots[path]
        elif path.endswith(("/start", "/stop")):
            root, number, action = path.rsplit("/", 2)
            bot = next(row for row in self.bots[root] if row["id"] == int(number))
            if action == "start":
                bot["history"].append(
                    dict(
                        **json.loads(request.content),
                        execution_id=int(number),
                        started_ms=self.started_ms,
                        ended_ms=None,
                    )
                )
                if number == "3":
                    self.slow.set()
                    await self.resume.wait()
            else:
                bot["history"][0].update(
                    ended_ms=151 * MINUTE,
                    retain_entries=json.loads(request.content).get("retain_entries", False),
                )
            result = bot["history"][0]
        else:
            return await self.transport(request)
        return httpx.Response(200, json=result)

    async def demo_pair_response(self, request):
        path = request.url.path
        if path == "/connection":
            result = dict(environment="demo", account_id=request.url.params["account_id"])
        elif path == "/accounts/demo/23":
            result = dict(self.account, accountId="23", equity="84", freeMargin="84", balance="84")
        elif path == "/accounts/demo-orders":
            account = request.headers["X-Account-Id"]
            self.assertIn(account, ("42", "23"))
            return self.demo_result(request, account, "10")
        elif path == "/bots/demo/23/2/commands":
            self.market_intent = json.loads(request.content)
            self.intents.append(self.market_intent)
            result = dict(status="pending")
        elif path.startswith("/bots/demo/23/2/commands/"):
            result = self.save_outcome(request)
        else:
            return await self.pair_response(request)
        return httpx.Response(200, json=result)

    async def test_concurrent_equity_entry_and_retained_order_keep_their_accounts(self):
        client = self.pair_client(
            [("demo", a, "BTCUSD", "7") for a in ("42", "23")], self.demo_pair_response
        )
        resting, market = self.paths
        self.bots["/bots/demo/42"][0]["configuration"].update(
            strategy_id="resting_test",
            strategy_version=1,
            execution_mode="orders",
            parameters={},
            execution=dict(
                allowed_directions="long_only",
                sizing=dict(mode="units", value="0.05", leverage="1"),
                stop_loss=dict(mode="strategy"),
                take_profit=dict(mode="none"),
            ),
        )
        self.bots["/bots/demo/23"][0]["configuration"]["execution"].update(
            sizing=dict(mode="equity_exposure", value="12", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        self.intents, self.sent, self.fills = [], [], []
        self.outcomes, self.attribution = {}, {}
        self.entry_result = None
        resting_events, market_events = asyncio.Queue(), asyncio.Queue()
        self.queues["account-events:v1:demo:42"] = resting_events
        self.queues["account-events:v1:demo:23"] = market_events
        runs = {}
        for path in self.paths:
            response = await client.post(
                path + "/start", json=dict(request_id=str(uuid4()), demo_orders=True)
            )
            runs[path] = dict(execution_id=response.raise_for_status().json()["execution_id"])
        for account in ("42", "23"):
            self.queues[f"candles:{account}:BTCUSD:M1"].put_nowait([("150-0", candle(150))])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        commands = {order["account_id"]: order for order in self.sent}
        intents = {intent["command_id"]: intent for intent in self.intents}
        entry = self.market_intent
        self.assertEqual(entry["command_id"], commands["23"]["command_id"])
        self.assertEqual(entry["execution_id"], runs[market]["execution_id"])
        self.assertEqual(entry["equity"], "84")
        self.assertEqual(entry["valuation_ms"], 149 * MINUTE)
        self.assertEqual(entry["quantity"], "0.10")
        self.assertEqual(commands["23"]["quantity"], "0.10")
        identity = commands["42"]["command_id"]
        self.assertEqual(intents[identity]["execution_id"], runs[resting]["execution_id"])
        self.assertEqual(intents[identity]["equity"], "42")
        self.assertEqual(intents[identity]["quantity"], "0.05")
        self.assertEqual(commands["42"]["quantity"], "0.05")
        row = dict(instrumentId="7", side="BUY", price="101.75", time=str(150 * MINUTE))
        order = dict(row, kind="order", id="10", clientOrderId=identity, quantity="0.05")
        resting_events.put_nowait([("151-0", order)])
        await self.wait_for_demo(
            lambda: self.outcomes.get(identity, {}).get("status") == "accepted"
        )
        stop = await client.post(resting + "/stop", json=dict(runs[resting], retain_entries=True))
        self.assertTrue(stop.raise_for_status().json()["retain_entries"])
        deal = dict(
            row, kind="deal", id="55", orderId="10", positionId="35", time=str(152 * MINUTE)
        )
        resting_events.put_nowait(
            [
                ("152-0", dict(deal, quantity="0.02")),
                ("152-1", dict(order, quantity="0.03", time=deal["time"])),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "partial")
        self.assertEqual(self.outcomes[identity]["remaining"], "0.03")
        self.assertEqual(self.outcomes[identity]["fills"][0]["deal_id"], "55")
        self.assertFalse(self.fills)
        market_events.put_nowait([("152-0", dict(deal, price="100", quantity="0.10"))])
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual(self.attribution, {"55": market + "/commands/" + entry["command_id"]})
        self.assertEqual([fill["price"] for fill in self.fills], ["100"])
        self.assertEqual(self.outcomes[identity]["remaining"], "0.03")
        [partial] = self.outcomes[identity]["fills"]
        self.assertEqual((partial["price"], partial["quantity"]), ("101.75", "0.02"))
        self.assertEqual(len(self.sent), 2)

    async def test_verified_pairs_require_matching_confirmation_and_convert_each_entry(self):
        async def route(request):
            path = request.url.path
            if path == "/accounts/live/23":
                return httpx.Response(
                    200,
                    json=dict(
                        self.account,
                        accountId="23",
                        environment="live",
                        valuation=dict(costs="0", digits=2, routes={"7": ["9"]}),
                    ),
                )
            if path in ("/accounts/demo-orders", "/accounts/live-orders"):
                order = json.loads(request.content)
                self.assertEqual(path, f"/accounts/{order['environment']}-orders")
                return self.demo_result(request, order["account_id"])
            if path.endswith("/commands"):
                intent = json.loads(request.content)
                self.assertEqual(path, self.paths[intent["execution_id"] - 1] + "/commands")
                self.intents.append(intent)
                return httpx.Response(200, json=dict(status="pending"))
            if "/commands/" in path:
                return httpx.Response(200, json=self.save_outcome(request))
            return await self.pair_response(request)

        client = self.pair_client(
            [
                ("demo", "42", "BTCUSD", "7"),
                ("demo", "42", "GBPEUR", "8"),
                ("live", "23", "BTCUSD", "7"),
            ],
            route,
        )
        self.resume.set()
        self.entry_result = None
        self.intents, self.sent = [], []
        self.config["execution"].update(
            sizing=dict(mode="exposure", value="10", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        self.account.update(
            symbols={"7": "BTCUSD", "8": "GBPEUR"},
            valuation=dict(costs="0", digits=2, routes={"7": [], "8": ["-9"]}),
        )
        self.enterContext(
            patch("live_trading.accounts.valuation.now_ms", return_value=150 * MINUTE)
        )
        self.redis.xrevrange.return_value = [("1-0", dict(b="1.25", a="1.26", t=str(150 * MINUTE)))]
        for account in ("demo:42", "live:23"):
            self.queues[f"account-quotes:v1:{account}:7"] = asyncio.Queue()
            self.queues[f"account-quotes:v1:{account}:8"] = asyncio.Queue()
            self.queues[f"account-quotes:v1:{account}:9"] = asyncio.Queue()
        live = self.paths[2] + "/start"
        self.assertEqual(
            (await client.post(live, json=dict(START, live_orders=True))).status_code, 409
        )
        routes = {("demo", "42", "8", "GBPEUR"), ("live", "23", "7", "BTCUSD")}
        self.enterContext(patch("live_trading.execution.demo_execution.VERIFIED_ROUTES", routes))
        self.assertEqual(
            (await client.post(live, json=dict(START, demo_orders=True))).status_code, 403
        )
        [bot] = (await client.get("/bots/live/23")).raise_for_status().json()
        self.assertTrue(bot["live_orders"])
        self.assertNotIn("demo_orders", bot)
        for path, (environment, account, symbol, instrument) in zip(
            self.paths, self.markets, strict=True
        ):
            result = await client.post(
                path + "/start", json={"request_id": str(uuid4()), environment + "_orders": True}
            )
            result.raise_for_status()
        for environment, account, symbol, instrument in self.markets:
            self.queues[f"candles:{account}:{symbol}:M1"].put_nowait([("150-0", candle(150))])
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertCountEqual(
            [
                (m["environment"], m["account_id"], m["instrument_id"], m["quantity"])
                for m in self.sent
            ],
            [("demo", "42", "7", "0.10"), ("demo", "42", "8", "0.12"), ("live", "23", "7", "0.07")],
        )

    async def test_unattended_pairs_survive_another_stop_and_permission_change(self):
        client = self.pair_client()
        confirmations = {}

        async def start(index):
            response = await client.post(
                self.paths[index] + "/start", json=dict(request_id=str(uuid4()))
            )
            confirmations[index] = dict(
                execution_id=response.raise_for_status().json()["execution_id"]
            )

        async def targets(root, index, count):
            async with asyncio.timeout(4):
                while True:
                    await asyncio.sleep(0.01)
                    rows = (await client.get(root)).raise_for_status().json()
                    if len(rows[index]["targets"]) >= count:
                        return rows[index]["targets"]

        demo, live = self.bots
        delayed = asyncio.create_task(start(2))
        await asyncio.wait_for(self.slow.wait(), 2)
        await asyncio.gather(start(0), start(1))
        await asyncio.sleep(0.1)
        self.resume.set()
        await delayed
        self.assertNotIn("mock-secret", (await client.get("/bots/catalog")).text)
        for queue in self.queues.values():
            queue.put_nowait([("150-0", candle(150))])
        for root, index in [(demo, 0), (demo, 1), (live, 0)]:
            self.assertEqual(
                await targets(root, index, 1), [dict(boundary_ms=150 * MINUTE, target=1)]
            )
        (await client.post(self.paths[0] + "/stop", json=confirmations[0])).raise_for_status()
        self.permission = "Monitoring only"
        (await client.get("/account?environment=live&account_id=23")).raise_for_status()
        await asyncio.sleep(0.1)
        for queue in self.queues.values():
            queue.put_nowait([(f"{i}-0", candle(i)) for i in range(151, 221)])
        self.assertEqual((await targets(demo, 1, 2))[-1], dict(boundary_ms=220 * MINUTE, target=0))
        self.assertNotIn("targets", (await client.get(demo)).json()[0])
        await asyncio.wait_for(self.consumed.wait(), 2)
        live_bot = (await client.get(live)).json()[0]
        self.assertEqual(live_bot["reason"], "Monitoring only")
        self.assertEqual(len(live_bot["targets"]), 1)
        self.permission = "Trading"
        (await client.get("/account?environment=live&account_id=23")).raise_for_status()
        self.queues["candles:23:BTCUSD:M1"].put_nowait(
            [(f"{i}-0", candle(i)) for i in range(221, 336)]
        )
        self.assertEqual((await targets(live, 0, 2))[-1]["target"], 1)
        for index in (1, 2):
            (
                await client.post(self.paths[index] + "/stop", json=confirmations[index])
            ).raise_for_status()

    async def test_resting_partial_during_cancel_reservation_uses_latest_remainder(self):
        await self.open_entries()
        self.release_reservation = asyncio.Event()
        identity = self.sent[0]["command_id"]
        try:
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            await self.wait_for_demo(lambda: len(self.intents) == 2)
            row = dict(
                instrumentId="7",
                side="BUY",
                quantity="0.02",
                time=str(151 * MINUTE),
                price="101.75",
            )
            await self.facts.put(
                [
                    dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                    dict(row, kind="position", id="35"),
                    dict(row, kind="order", id="10", quantity="0.03"),
                ]
            )
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "partial")
        finally:
            self.release_reservation.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["resting"]["remaining"], "0.03")
        self.assertEqual(self.sent[1]["command_id"], self.intents[1]["command_id"])

    async def test_resting_lost_cancel_reservation_recovers_by_command_id(self):
        await self.open_entries()
        self.lose_intent = "cancel"
        self.lose_history = True
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        identity = self.intents[1]["command_id"]
        self.assertEqual(self.sent[1]["command_id"], identity)
        await self.cancelled()
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        self.assertEqual(len(self.intents), 2)
        self.assertEqual(len(self.sent), 2)

    async def test_resting_lost_stop_and_readback_resumes_default_cleanup(self):
        await self.open_entries()
        self.lose_stop = self.lose_history = True
        response = await self.client.post(self.path + "/stop", json=CONFIRMATION)
        self.assertEqual(response.status_code, 503)
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["resting"]["target"], "10")
        self.assertEqual(self.intents[1]["execution_id"], CONFIRMATION["execution_id"])
        self.assertIsNone(self.history[0]["ended_ms"])

    async def test_resting_lost_stop_recovers_retention_from_original_run(self):
        await self.open_entries()
        self.lose_stop = True
        response = await self.client.post(
            self.path + "/stop", json=dict(CONFIRMATION, retain_entries=True)
        )
        response.raise_for_status()
        self.assertEqual(response.json()["execution_id"], CONFIRMATION["execution_id"])
        self.assertTrue(response.json()["retain_entries"])
        await self.cancelled()
        identity = self.sent[0]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        self.assertEqual(len(self.sent), 1)

    async def test_retained_entry_stays_with_stopped_execution_during_delayed_ack(self):
        self.delayed = asyncio.Event()
        await self.open_entries(replace=True)
        identity = self.sent[0]["command_id"]
        response = await self.client.post(
            self.path + "/stop", json=dict(CONFIRMATION, retain_entries=True)
        )
        response.raise_for_status()
        self.delayed.set()
        await self.wait_for_demo(lambda: identity in self.outcomes)
        row = dict(
            instrumentId="7", side="BUY", quantity="0.02", time=str(151 * MINUTE), price="101.75"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(row, kind="order", id="10", quantity="0.03"),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "partial")
        self.assertEqual(self.outcomes[identity]["remaining"], "0.03")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.intents[0]["execution_id"], CONFIRMATION["execution_id"])

    async def restart_entries(self, *, retained=False, cancelling=False):
        self.config["execution"].update(sizing=dict(mode="units", value="0.05"))
        self.intents = []
        self.sent = []
        self.outcomes = {}
        self.entry_result = None
        self.facts = asyncio.Queue()
        self.snapshots = []
        submit = dict(
            command_id=str(uuid4()),
            **CONFIRMATION,
            entry="buy",
            side="BUY",
            quantity="0.05",
            signal_ms=150 * MINUTE,
            boundary_ms=150 * MINUTE,
            status="unknown",
            fills=[],
            resting=dict(action="submit", kind="LIMIT", price="101.75"),
        )
        trades = [submit]
        if cancelling:
            trades.append(
                dict(
                    submit,
                    command_id=str(uuid4()),
                    boundary_ms=151 * MINUTE,
                    resting=dict(action="cancel", target="10", remaining="0.05"),
                )
            )
        self.history = [
            dict(
                **CONFIRMATION,
                **START,
                started_ms=self.started_ms,
                ended_ms=151 * MINUTE,
                retain_entries=retained,
                trades=trades,
            )
        ]
        self.active_entry = dict(
            id="10",
            instrumentId="7",
            symbol="BTCUSD",
            side="BUY",
            quantity="0.05",
            time=150 * MINUTE,
            price="101.75",
            clientOrderId=submit["command_id"],
        )
        self.account.update(time=152 * MINUTE, orders=[self.active_entry])
        return submit["command_id"]

    async def test_live_resting_restart_tracks_retained_fill_on_original_account(self):
        identity = await self.restart_entries(retained=True)
        self.account.update(environment="live", accountId="23")
        self.path = "/bots/live/23/1"

        async def broker(request):
            path = request.url.path
            if path == "/bot-recovery":
                return httpx.Response(200, json=[dict(environment="live", account_id="23")])
            if path == "/bots/live/23":
                return httpx.Response(
                    200,
                    json=[
                        dict(
                            id=1,
                            instrument_id="7",
                            environment="live",
                            account_id="23",
                            configuration=self.config,
                            history=self.history,
                        )
                    ],
                )
            if path == "/accounts/live/23":
                return httpx.Response(200, json=self.account)
            if path == "/manual-actions/cancellations":
                self.assertEqual(request.url.params["environment"], "live")
                self.assertEqual(request.url.params["accountId"], "23")
                return httpx.Response(200, json=[])
            self.assertTrue(path.startswith(self.path + "/resting/"), path)
            return self.trading(request)

        app = create_app(
            "http://broker",
            httpx.MockTransport(broker),
            Supervisor(self.redis, self.redis),
            database_url="http://db",
        )
        async with app.router.lifespan_context(app):
            await self.wait_for_demo(
                lambda: self.outcomes.get(identity, {}).get("status") == "accepted"
            )
            await self.facts.put(
                [
                    dict(
                        kind="deal",
                        id="55",
                        orderId="10",
                        positionId="35",
                        instrumentId="7",
                        side="BUY",
                        quantity="0.05",
                        time=str(159 * MINUTE),
                        price="101.75",
                    ),
                    dict(kind="removeOrder", id="10", time=str(159 * MINUTE)),
                ]
            )
            await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
            self.assertEqual(self.outcomes[identity]["fills"][0]["deal_id"], "55")
            self.assertEqual(self.sent, [])

    async def test_resting_restart_resolves_unknown_then_cancels_once_and_keeps_late_fill(self):
        identity = await self.restart_entries()
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.sent)
            self.assertEqual(
                self.sent[0]["resting"], dict(action="cancel", target="10", remaining="0.05")
            )
            self.assertEqual(self.intents[0]["execution_id"], CONFIRMATION["execution_id"])
            await self.cancelled()
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
            await self.facts.put(
                [
                    dict(
                        kind="deal",
                        id="55",
                        orderId="10",
                        positionId="35",
                        instrumentId="7",
                        side="BUY",
                        quantity="0.02",
                        time=str(159 * MINUTE),
                        price="101.75",
                    )
                ]
            )
            await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
            self.assertEqual(self.outcomes[identity]["fills"][0]["quantity"], "0.02")
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(len(self.history), 1)

    async def test_resting_restart_does_not_repeat_unknown_cancellation_or_cancel_retained(self):
        await self.check_restart_choice(True)

    async def test_retention_releases_untriggered_reserved_cancellation(self):
        await self.restart_entries(retained=True, cancelling=True)
        cancel = self.history[0]["trades"][1]
        cancel["status"] = "reserved"
        async with self.app.router.lifespan_context(self.app):
            identity = cancel["command_id"]
            await self.wait_for_demo(lambda: identity in self.outcomes)
            self.assertEqual(self.outcomes[identity]["status"], "rejected")
            self.assertFalse(self.sent)

    async def test_resting_restart_dispatches_reserved_cancellation_once(self):
        await self.restart_entries(cancelling=True)
        cancel = self.history[0]["trades"][1]
        cancel["status"] = "reserved"
        self.intents.append(cancel)
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.sent)
            identity = cancel["command_id"]
            self.assertEqual(self.sent[0]["command_id"], identity)
            await self.cancelled()
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(len(self.intents), 1)

    async def test_resting_restart_completes_cancellation_after_saved_full_fill(self):
        await self.restart_entries(cancelling=True)
        submit, cancel = self.history[0]["trades"]
        deal = dict(self.active_entry, id="55", orderId="10", positionId="35")
        self.account.update(orders=[], deals=[deal])
        fill = dict(
            deal_id="55",
            order_id="10",
            position_id="35",
            quantity="0.05",
            price="101.75",
            time=150 * MINUTE,
        )
        submit.update(status="filled", order_id="10", fills=[fill], remaining="0")
        async with self.app.router.lifespan_context(self.app):
            identity = cancel["command_id"]
            await self.wait_for_demo(lambda: identity in self.outcomes)
            self.assertEqual(self.outcomes[identity]["status"], "filled")
            self.assertEqual(self.outcomes[identity]["order_id"], "10")
            self.assertFalse(self.sent)

    async def test_resting_restart_tracks_prior_cancellation(self):
        await self.check_restart_choice(False)

    async def check_restart_choice(self, retained):
        identity = await self.restart_entries(retained=retained, cancelling=not retained)
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: identity in self.outcomes)
            self.assertEqual(self.outcomes[identity]["status"], "accepted")
            await self.cancelled()
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
            if not retained:
                cancel = self.history[0]["trades"][1]["command_id"]
                await self.wait_for_demo(
                    lambda: self.outcomes.get(cancel, {}).get("status") == "cancelled"
                )
            self.assertFalse(self.sent)

    async def test_resting_restart_waits_for_consistent_order_scope_and_history(self):
        identity = await self.restart_entries()
        self.account.update(
            orderHistory=[
                dict(self.active_entry, status="ORDER_STATUS_CANCELLED", executedQuantity="0")
            ],
        )
        ready = asyncio.Event()

        async def publish_ready(key, *args, **kwargs):
            if key == "workspace:v1:demo:42:ready":
                ready.set()

        self.redis.set.side_effect = publish_ready
        async with self.app.router.lifespan_context(self.app):
            async with asyncio.timeout(4):
                await ready.wait()
            self.assertTrue(self.snapshots)
            refresh = "/account?refresh=true&environment=demo&account_id=42"
            for change in (dict(instrumentId="8"), dict(side="SELL"), dict(quantity="0.08")):
                self.account.update(orderHistory=[], orders=[dict(self.active_entry, **change)])
                (await self.client.get(refresh)).raise_for_status()
                await asyncio.sleep(0.02)
                self.assertFalse(self.sent)
                self.assertNotIn(identity, self.outcomes)
            self.account.update(orders=[self.active_entry])
            (await self.client.get(refresh)).raise_for_status()
            await self.wait_for_demo(lambda: self.sent)
            self.assertEqual(self.sent[0]["resting"]["target"], "10")

    async def test_resting_shutdown_attempts_default_cleanup_before_closing_runtime(self):
        async with self.app.router.lifespan_context(self.app):
            await self.open_entries()
        self.assertEqual(self.history[0]["end_reason"], "Service shutdown")
        self.assertEqual([o["resting"]["action"] for o in self.sent], ["submit", "cancel"])

    async def test_resting_shutdown_matches_order_when_submit_ack_arrives_during_close(self):
        self.delayed = asyncio.Event()
        async with self.app.router.lifespan_context(self.app):
            await self.open_entries(missed=True)
            await self.facts.put(
                [
                    dict(
                        kind="order",
                        id="10",
                        instrumentId="7",
                        price="101.75",
                        side="BUY",
                        quantity="0.05",
                        time=str(150 * MINUTE),
                    )
                ]
            )
            asyncio.get_running_loop().call_later(0.15, self.delayed.set)
        self.assertEqual([o["resting"]["action"] for o in self.sent], ["submit", "cancel"])
        self.assertEqual(self.outcomes[self.sent[0]["command_id"]]["order_id"], "10")

    async def test_resting_fill_persists_while_submit_is_awaiting_ack(self):
        self.delayed = asyncio.Event()
        await self.open_entries()
        await self.check_fill_before_ack()

    async def test_resting_fill_persists_while_stop_cancellation_is_awaiting_ack(self):
        await self.open_entries()
        self.delayed = asyncio.Event()
        await self.check_fill_before_ack()

    async def check_fill_before_ack(self):
        identity = self.sent[0]["command_id"]
        try:
            (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
            await self.wait_for_demo(lambda: len(self.sent) == 2)
            row = dict(
                instrumentId="7",
                side="BUY",
                quantity="0.02",
                time=str(151 * MINUTE),
                price="101.75",
            )
            await self.facts.put(
                [
                    dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                    dict(row, kind="position", id="35"),
                    dict(row, kind="order", id="10", quantity="0.03"),
                ]
            )
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "partial")
            await self.cancelled()
            await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        finally:
            self.delayed.set()
        cancel = self.sent[1]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes.get(cancel, {}).get("status") == "cancelled")
        self.assertEqual(self.outcomes[identity]["fills"][0]["position_id"], "35")
        self.assertEqual(len(self.sent), 2)

    async def test_resting_default_stop_refreshes_stale_recovery_before_cancelling(self):
        identity = await self.restart_entries()
        self.account.update(stale=True)
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: identity in self.outcomes)
            self.assertFalse(self.sent)
            self.account.update(stale=False, time=153 * MINUTE)
            loop = asyncio.get_running_loop()
            now = loop.time
            with patch.object(loop, "time", lambda: now() + 11):
                await self.facts.put([dict(kind="balance", balance="50", version="1")])
                await self.wait_for_demo(lambda: self.sent)
            self.assertEqual(len(self.snapshots), 2)
            self.assertEqual(self.sent[0]["resting"]["target"], "10")

    async def test_resting_entry_valuation_is_saved_with_the_rounded_volume(self):
        await self.open_entries(units="0.059")
        self.assertEqual(self.intents[0]["equity"], "42")
        self.assertEqual(self.intents[0]["currency"], "USD")
        self.assertEqual(self.intents[0]["valuation_ms"], 149 * MINUTE)
        self.assertEqual(self.intents[0]["quantity"], "0.05")
        self.assertEqual(self.sent[0]["quantity"], "0.05")

    async def test_resting_margin_blocks_initial_submission(self):
        self.account.update(freeMargin="0", usedMargin="42")
        await self.open_entries(blocked=True)
        await self.expect_margin_refusal()
        self.assertFalse(self.sent or self.intents)

    async def test_replacement_margin_does_not_block_cancellation(self):
        await self.open_entries(replace=True)
        self.expected_margin = "42.01"
        await self.advance_orders(155, 2)
        self.assertEqual(self.sent[1]["resting"]["action"], "cancel")
        self.assertNotIn("equity", self.intents[1])
        await self.cancelled()
        await self.expect_margin_refusal()
        self.assertEqual(len(self.sent), 2)

    async def expect_margin_refusal(self):
        async with asyncio.timeout(3):
            while True:
                bot = (await self.client.get("/bots/demo/42")).json()[0]
                if bot.get("reason") == "Insufficient free margin for this entry":
                    return
                await asyncio.sleep(0.01)

    async def test_confirmed_resting_entries_follow_events_without_snapshot_polling(self):
        await self.open_entries()
        self.snapshots = []
        loop = asyncio.get_running_loop()
        now = loop.time
        row = dict(
            instrumentId="7", side="BUY", quantity="0.02", time=str(151 * MINUTE), price="101.75"
        )
        with patch.object(loop, "time", side_effect=lambda: now() + 11):
            await self.facts.put(
                [
                    dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                    dict(row, kind="position", id="35"),
                    dict(row, kind="order", id="10", quantity="0.03"),
                ]
            )
            await self.wait_for_demo(
                lambda: (
                    self.snapshots
                    or self.outcomes[self.sent[0]["command_id"]]["status"] == "partial"
                )
            )
            self.assertFalse(self.snapshots)
        with patch.object(loop, "time", side_effect=lambda: now() + 22):
            await self.cancelled()
            await self.wait_for_demo(
                lambda: (
                    self.snapshots
                    or self.outcomes[self.sent[0]["command_id"]]["status"] == "cancelled"
                )
            )
            self.assertFalse(self.snapshots)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_resting_entry_rejection_then_fill_during_replacement(self):
        await self.open_entries()
        first = self.sent[0]
        self.assertEqual(
            first["resting"],
            dict(action="submit", kind="LIMIT", price="101.75", expiry=180 * MINUTE),
        )
        await self.advance_orders(155, 2)
        self.assertEqual(self.sent[1]["resting"]["action"], "update")
        await self.wait_for_demo(
            lambda: any(r["status"] == "rejected" for r in self.outcomes.values())
        )
        await self.advance_orders(160, 3)
        self.assertEqual(self.sent[2]["resting"]["action"], "cancel")
        row = dict(
            instrumentId="7", side="BUY", quantity="0.02", time=str(160 * MINUTE), price="101.75"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(row, kind="order", id="10", quantity="0.03"),
            ]
        )

        def outcome():
            return self.outcomes[first["command_id"]]

        await self.wait_for_demo(lambda: outcome()["status"] == "partial")
        self.assertEqual(outcome()["remaining"], "0.03")
        self.assertEqual(outcome()["fills"][0]["position_id"], "35")
        await self.cancelled()
        await self.advance_orders(165, 4)
        self.assertEqual(
            [o["resting"]["action"] for o in self.sent], ["submit", "update", "cancel", "protect"]
        )
        self.assertEqual(self.sent[-1]["resting"]["target"], "35")
        await self.confirm_resting_protection(row, "pending")
        self.assertEqual(outcome()["status"], "cancelled")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_resting_fill_before_acknowledgement_keeps_late_deal_after_stop(self):
        await self.open_entries(replace=True, unknown=True, missed=True)
        identity = self.sent[0]["command_id"]
        await self.facts.put(
            [
                dict(
                    kind="removeOrder",
                    id="10",
                    clientOrderId=identity,
                    status="filled",
                    executedQuantity="0.05",
                    time=str(151 * MINUTE),
                )
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "filled")
        self.assertEqual(self.outcomes[identity]["remaining"], "0")
        self.assertEqual(self.outcomes[identity]["fills"], [])
        await self.check_delayed_resting_deal(identity, "0.05")

    async def test_resting_expiry_retains_execution_despite_stale_removal(self):
        await self.open_entries(replace=True)
        identity = self.sent[0]["command_id"]
        removal = dict(kind="removeOrder", id="10", status="expired")
        await self.facts.put(
            [
                dict(removal, executedQuantity="0.02", time=str(152 * MINUTE)),
                dict(removal, executedQuantity="0.01", time=str(151 * MINUTE)),
                dict(
                    kind="deal",
                    id="54",
                    orderId="10",
                    positionId="34",
                    instrumentId="7",
                    side="BUY",
                    quantity="0.01",
                    price="101.75",
                    time=str(151 * MINUTE),
                ),
                dict(kind="removePosition", id="34", time=str(153 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "expired")
        await self.check_delayed_resting_deal(identity, "0.01")

    async def check_delayed_resting_deal(self, identity, quantity):
        await self.advance_orders(155, 1)
        await self.wait_for_demo(self.events.empty)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        row = dict(
            instrumentId="7", side="BUY", quantity=quantity, price="101.75", time=str(151 * MINUTE)
        )
        await self.facts.put([dict(row, kind="deal", id="56", orderId="10", positionId="35")])
        await self.wait_for_demo(
            lambda: any(f["deal_id"] == "56" for f in self.outcomes[identity]["fills"])
        )
        self.assertEqual(self.outcomes[identity]["fills"][-1]["quantity"], quantity)
        self.assertEqual(len(self.sent), 1)

    async def test_resting_quantity_drop_survives_cancellation_before_deal_delivery(self):
        await self.open_entries(replace=True)
        await self.advance_orders(155, 2)
        identity = self.sent[0]["command_id"]
        row = dict(
            instrumentId="7", side="BUY", quantity="0.03", price="101.75", time=str(156 * MINUTE)
        )
        await self.facts.put(
            [
                dict(row, kind="order", id="10"),
                dict(kind="removeOrder", id="10", status="cancelled", time=str(157 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        self.assertEqual(self.outcomes[identity]["fills"], [])
        self.assertEqual(len(self.sent), 2)
        await self.advance_orders(160, 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.facts.put(
            [dict(row, kind="deal", id="55", orderId="10", positionId="35", quantity="0.02")]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
        self.assertEqual(len(self.sent), 2)

    async def test_resting_cancellation_before_deal_prevents_replacement_and_keeps_late_fill(self):
        await self.open_entries(replace=True)
        await self.advance_orders(155, 2)
        await self.facts.put(
            [
                dict(
                    kind="removeOrder",
                    id="10",
                    status="cancelled",
                    executedQuantity="0.02",
                    time=str(156 * MINUTE),
                )
            ]
        )
        identity = self.sent[0]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        row = dict(
            instrumentId="7", side="BUY", quantity="0.02", time=str(155 * MINUTE), price="101.75"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
        self.assertEqual(self.outcomes[identity]["fills"][0]["quantity"], "0.02")
        self.assertEqual(len(self.sent), 2)

    async def check_cancelled_successor(self, replace):
        await self.open_entries(replace=replace, cancel=True)
        await self.advance_orders(155, 2)
        original, cancellation = (o["command_id"] for o in self.sent)
        self.assertEqual(self.sent[1]["resting"]["target"], "10")
        await self.cancelled()
        await self.wait_for_demo(lambda: self.outcomes[cancellation]["status"] == "cancelled")
        self.assertEqual(self.outcomes[original]["status"], "cancelled")
        await self.advance_orders(160, 3)
        self.assertEqual([intent["entry"] for intent in self.intents], ["buy", "buy", "other"])
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_strategy_cancel_withdraws_type_changing_resting_update(self):
        await self.check_cancelled_successor(False)

    async def test_strategy_cancel_withdraws_replace_group_successor_by_new_key(self):
        await self.check_cancelled_successor(True)

    async def check_latest_successor(self, replace):
        await self.open_entries(replace=replace, revise=True)
        await self.advance_orders(155, 2)
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.intents[2]["entry"], "latest" if replace else "buy")
        self.assertEqual(
            self.sent[2]["resting"], dict(action="submit", kind="STOP", price="106.25")
        )
        self.assertEqual(self.intents[2]["signal_ms"], (155 if replace else 150) * MINUTE)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_resting_update_revises_the_queued_successor(self):
        await self.check_latest_successor(False)

    async def test_replace_group_keeps_only_the_last_queued_successor(self):
        await self.check_latest_successor(True)

    async def test_replacement_waits_for_cancellation_and_expires_at_original_boundary(self):
        await self.open_entries()
        await self.advance_orders(155, 2)
        await self.advance_orders(160, 3)
        self.assertEqual(
            [o["resting"]["action"] for o in self.sent], ["submit", "update", "cancel"]
        )
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) == 4)
        replacement = self.sent[-1]
        self.assertEqual(
            replacement["resting"],
            dict(action="submit", kind="STOP", price="105.25", expiry=180 * MINUTE),
        )
        await self.facts.put(
            [dict(kind="removeOrder", id="13", time=str(180 * MINUTE), status="expired")]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[replacement["command_id"]]["status"] == "expired"
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def cancelled(self):
        await self.facts.put(
            [dict(kind="removeOrder", id="10", time=str(160 * MINUTE + 10), status="cancelled")]
        )

    async def manual_cancel_entry(self):
        self.missed_close = True
        with patch("live_trading.accounts.workspace.time") as clock:
            clock.time_ns.return_value = (149 * MINUTE + 200) * 1_000_000
            result = await self.client.post(
                "/actions",
                json=dict(
                    accountId="42",
                    environment="demo",
                    commandId=str(uuid4()),
                    action="cancel",
                    targetId="10",
                    instrumentId="7",
                    side="BUY",
                    remaining="0.05",
                    quantity=None,
                ),
            )
        self.assertEqual(result.raise_for_status().json()["status"], "confirmed")

    async def test_manual_cancel_during_resting_acknowledgement_prevents_sibling(self):
        self.delayed = asyncio.Event()
        await self.open_entries(group=True)
        await self.manual_cancel_entry()
        self.delayed.set()
        await self.wait_for_demo(
            lambda: self.outcomes.get(self.sent[0]["command_id"], {}).get("consumed")
        )
        self.assertEqual(len(self.sent), 1)
        await self.advance_orders(155, 2)
        self.assertEqual(self.intents[1]["entry"], "independent")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_restart_cancels_only_retained_sibling_of_consumed_signal(self):
        await self.restart_entries(retained=True)
        self.account.update(orders=self.retained_siblings())
        self.history[0]["trades"][0].update(order_id="10", status="cancelled", consumed=True)
        await self.check_retained_sibling()

    async def test_restart_after_manual_confirmation_before_observer_saves_signal(self):
        await self.restart_entries(retained=True)
        self.manual_targets = ["10"]
        self.account.update(
            orders=self.retained_siblings(),
            orderHistory=[
                dict(self.active_entry, status="ORDER_STATUS_CANCELLED", executedQuantity="0")
            ],
        )
        await self.check_retained_sibling()

    async def test_restart_during_manual_dispatch_never_repeats_target(self):
        await self.restart_entries(retained=True)
        self.manual_targets = ["10"]
        self.account.update(orders=[self.active_entry, *self.retained_siblings()])
        await self.check_retained_sibling()

    async def test_manual_recovery_waits_for_matching_order_before_consuming_signal(self):
        await self.restart_entries(retained=True)
        self.manual_targets = ["10"]
        siblings = self.retained_siblings()
        self.account.update(orders=[dict(self.active_entry, instrumentId="8"), *siblings])
        async with self.app.router.lifespan_context(self.app):
            sibling = self.history[0]["trades"][1]["command_id"]
            await self.wait_for_demo(lambda: sibling in self.outcomes)
            self.assertFalse(self.outcomes[sibling].get("consumed"))
            self.assertFalse(self.sent)
            self.account.update(orders=[self.active_entry, *siblings])
            refresh = "/account?refresh=true&environment=demo&account_id=42"
            (await self.client.get(refresh)).raise_for_status()
            await self.wait_for_demo(lambda: self.sent)
            self.assertEqual([cmd["resting"]["target"] for cmd in self.sent], ["11"])

    def retained_siblings(self):
        trades = self.history[0]["trades"]
        original = trades[0]
        orders = []
        for target, minute in (("11", 150), ("12", 151)):
            identity = str(uuid4())
            trades.append(
                dict(
                    original,
                    entry=target,
                    command_id=identity,
                    signal_ms=minute * MINUTE,
                    boundary_ms=minute * MINUTE,
                )
            )
            orders.append(dict(self.active_entry, id=target, clientOrderId=identity))
        return orders

    async def check_retained_sibling(self):
        trades = self.history[0]["trades"]
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.sent)
            self.assertEqual([cmd["resting"]["target"] for cmd in self.sent], ["11"])
            self.assertFalse(self.outcomes[trades[2]["command_id"]].get("consumed"))

    async def test_manual_cancel_after_stop_overrides_retention_for_same_signal(self):
        await self.open_group_and_independent_entry()
        stop = await self.client.post(
            self.path + "/stop", json=dict(CONFIRMATION, retain_entries=True)
        )
        self.assertTrue(stop.raise_for_status().json()["retain_entries"])
        await self.manual_cancel_entry()
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual([cmd["resting"]["target"] for cmd in self.sent[3:]], ["11"])
        self.assertFalse(self.outcomes[self.sent[2]["command_id"]].get("consumed"))

    async def open_group_and_independent_entry(self):
        await self.open_entries(group=True)
        await self.advance_orders(155, 3)
        row = dict(
            kind="order",
            instrumentId="7",
            price="101.75",
            side="BUY",
            quantity="0.05",
            time=str(155 * MINUTE),
        )
        await self.facts.put([dict(row, id="11"), dict(row, id="12")])
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[2]["command_id"]]["status"] == "accepted"
        )

    async def test_manual_cancel_consumes_only_the_original_signal(self):
        await self.open_group_and_independent_entry()
        await self.manual_cancel_entry()
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual(self.sent[3]["resting"]["target"], "11")
        await self.cancelled()
        await self.advance_orders(160, 4)
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "cancelled"
        )
        self.assertTrue(self.outcomes[self.sent[1]["command_id"]]["consumed"])
        self.assertEqual(len(self.sent), 4)
        self.assertFalse(self.outcomes[self.sent[2]["command_id"]].get("consumed"))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def confirm_resting_protection(self, row, status):
        identity = self.sent[-1]["command_id"]
        await self.wait_for_demo(
            lambda: self.outcomes.get(identity, {}).get("status") == status
            and (status != "pending" or "order_id" in self.outcomes[identity])
        )
        initial = self.outcomes[identity]
        self.assertEqual(initial["status"], status)
        await self.facts.put(
            [dict(row, kind="position", id="35", stopLoss="99.750", time=str(166 * MINUTE))]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "accepted")
        self.assertEqual(self.outcomes[identity].get("order_id"), initial.get("order_id"))

    async def test_unknown_resting_entry_recovers_from_active_snapshot_before_history(self):
        await self.open_entries(group=True, unknown=True, missed=True)
        identity = self.sent[0]["command_id"]
        self.account.update(
            time=151 * MINUTE,
            orderHistory=[],
            orders=[
                dict(
                    id="10",
                    clientOrderId=identity,
                    instrumentId="7",
                    symbol="BTCUSD",
                    price="101.75",
                    side="BUY",
                    quantity="0.05",
                    time=150 * MINUTE,
                )
            ],
        )
        (
            await self.client.get("/account?refresh=true&environment=demo&account_id=42")
        ).raise_for_status()
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "accepted")
        self.assertEqual(self.outcomes[identity]["order_id"], "10")
        await self.manual_cancel_entry()
        await self.wait_for_demo(lambda: self.outcomes[identity].get("consumed"))
        self.assertEqual(len(self.sent), 1)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_unknown_resting_entry_binds_by_client_id_then_blocks_flat_only_entry(self):
        self.unknown_protection = True
        await self.open_entries(group=True, unknown=True)
        self.assertEqual(len(self.sent), 1)
        row = dict(
            instrumentId="7", side="BUY", quantity="0.05", time=str(151 * MINUTE), price="101.75"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(kind="removeOrder", id="10", time=str(151 * MINUTE)),
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "filled"
        )
        await self.advance_orders(165, 2)
        self.assertEqual(self.sent[1]["resting"]["action"], "protect")
        await self.confirm_resting_protection(row, "unknown")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_missed_position_removal_allows_fresh_entry_after_reconciled_close(self):
        await self.open_entries(replace=True)
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        row = dict(
            id="35",
            instrumentId="7",
            symbol="BTCUSD",
            side="BUY",
            quantity="0.05",
            price="101.75",
            time=151 * MINUTE,
        )
        opening = dict(row, id="55", positionId="35", orderId="10")
        self.account.update(time=152 * MINUTE, positions=[row], deals=[opening])
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "filled"
        )

        partial = dict(
            opening, id="56", side="SELL", orderId="11", quantity="0.02", time=153 * MINUTE
        )
        self.account.update(time=154 * MINUTE, positions=[], deals=[partial, opening])
        (await self.client.get(refresh)).raise_for_status()
        await self.advance_orders(156, 1)
        await self.wait_for_demo(self.events.empty)
        self.assertEqual(len(self.sent), 1)

        final = dict(partial, id="57", orderId="12", quantity="0.03", time=157 * MINUTE)
        self.account.update(time=158 * MINUTE, deals=[final, partial, opening])
        (await self.client.get(refresh)).raise_for_status()
        await self.advance_orders(160, 2)
        self.assertEqual(self.intents[1]["entry"], "other")
        self.assertEqual(self.sent[1]["boundary_ms"], 160 * MINUTE)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_market_update_waits_for_cancellation_and_ignores_inactive_ids(self):
        await self.open_entries(immediate=True)
        await self.advance_orders(155, 2)
        self.assertEqual(self.sent[1].get("resting", {}).get("action"), "cancel")
        self.assertEqual(len(self.intents), 2)
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertNotIn("resting", self.sent[2])
        self.assertEqual(self.sent[2]["boundary_ms"], 155 * MINUTE)

    async def test_market_update_revises_a_queued_successor(self):
        await self.open_entries(immediate=True, revise=True, replace=True)
        await self.advance_orders(155, 2)
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertNotIn("resting", self.sent[2])

    async def test_market_replacement_requires_confirmed_cancellation(self):
        await self.open_entries(replace=True, immediate=True)
        await self.advance_orders(155, 2)
        self.assertEqual(
            self.sent[1].get("resting"), dict(action="cancel", target="10", remaining="0.05")
        )
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertNotIn("resting", self.sent[2])
        self.assertEqual(self.sent[2]["boundary_ms"], 155 * MINUTE)

    async def test_intervening_partial_fill_aborts_market_replacement(self):
        await self.check_intervening_market_fill(replace=True)

    async def test_intervening_partial_fill_aborts_market_update(self):
        await self.check_intervening_market_fill(replace=False)

    async def check_intervening_market_fill(self, replace):
        await self.open_entries(replace=replace, immediate=True)
        await self.advance_orders(155, 2)
        self.assertEqual(self.sent[1].get("resting", {}).get("action"), "cancel")
        await self.facts.put(
            [
                dict(
                    kind="removeOrder",
                    id="10",
                    status="cancelled",
                    executedQuantity="0.02",
                    time=str(156 * MINUTE),
                ),
                dict(
                    kind="deal",
                    id="55",
                    orderId="10",
                    positionId="35",
                    instrumentId="7",
                    side="BUY",
                    price="101.75",
                    quantity="0.02",
                    time=str(155 * MINUTE),
                ),
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[1]["command_id"]]["status"] == "cancelled"
        )
        self.assertEqual(self.outcomes[self.sent[0]["command_id"]]["fills"][0]["deal_id"], "55")
        self.assertEqual(len(self.intents), 2)

    async def test_replace_group_cancels_the_old_identity_and_flat_only_rechecks_exposure(self):
        await self.open_entries(replace=True)
        await self.advance_orders(155, 2)
        self.assertEqual(
            self.sent[1]["resting"], dict(action="cancel", target="10", remaining="0.05")
        )
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.intents[2]["entry"], "successor")
        row = dict(
            instrumentId="7", side="BUY", quantity="0.05", price="101.75", time=str(161 * MINUTE)
        )
        await self.facts.put([dict(row, kind="order", id="12")])
        await self.advance_orders(160, 4)
        await self.facts.put(
            [
                dict(row, kind="order", id="13"),
                dict(row, kind="deal", id="56", orderId="12", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(kind="removeOrder", id="12", time=row["time"]),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) >= 5)
        self.assertEqual(
            self.sent[4]["resting"], dict(action="cancel", target="13", remaining="0.05")
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def replace_amended_group(self):
        self.accept_update = True
        await self.open_entries(merge=True)
        await self.advance_orders(155, 2)
        row = dict(
            kind="order",
            instrumentId="7",
            side="BUY",
            quantity="0.05",
            price="101.75",
            time=str(156 * MINUTE),
        )
        await self.facts.put([dict(row, id="11")])
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[1]["command_id"]]["status"] == "accepted"
        )
        await self.advance_orders(160, 3)
        await self.facts.put([dict(row, id="10", price="101.25", time=str(161 * MINUTE))])
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[2]["command_id"]]["status"] == "accepted"
        )
        await self.advance_orders(165, 4)
        await self.cancelled()
        await self.wait_for_demo(lambda: len(self.sent) >= 5)
        self.assertEqual([o["resting"]["action"] for o in self.sent[3:]], ["cancel", "cancel"])
        self.assertEqual({o["resting"]["target"] for o in self.sent[3:]}, {"10", "11"})
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "cancelled"
        )
        self.assertEqual(len(self.sent), 5)

    async def test_replacement_waits_for_every_amended_group_member(self):
        await self.replace_amended_group()
        await self.facts.put(
            [dict(kind="removeOrder", id="11", time=str(166 * MINUTE), status="cancelled")]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 6)
        self.assertEqual(self.intents[5]["entry"], "successor")
        self.assertEqual(self.sent[5]["resting"]["action"], "submit")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_replacement_aborts_when_second_group_member_partially_fills(self):
        await self.replace_amended_group()
        await self.facts.put(
            [
                dict(
                    kind="removeOrder",
                    id="11",
                    time=str(166 * MINUTE),
                    status="cancelled",
                    executedQuantity="0.02",
                )
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[1]["command_id"]]["status"] == "cancelled"
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        self.assertEqual(len(self.sent), 5)

    async def test_resting_expiry_leaves_unconfirmed_amendment_unknown(self):
        self.accept_update = True
        await self.open_entries()
        await self.advance_orders(155, 2)
        original, amendment = (order["command_id"] for order in self.sent)
        self.assertEqual(self.outcomes[amendment]["status"], "pending")
        await self.facts.put(
            [dict(kind="removeOrder", id="10", time=str(180 * MINUTE), status="expired")]
        )
        await self.wait_for_demo(lambda: self.outcomes[original]["status"] == "expired")
        self.assertEqual(self.outcomes[amendment], dict(status="unknown", order_id="10"))
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_resting_amendment_changes_replacement_group_and_flat_eligibility(self):
        self.accept_update = True
        await self.open_entries(amend=True)
        await self.advance_orders(155, 2)
        row = dict(
            instrumentId="7", side="BUY", quantity="0.05", price="101.25", time=str(156 * MINUTE)
        )
        await self.facts.put([dict(row, kind="order", id="10")])
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[1]["command_id"]]["status"] == "accepted"
        )
        await self.advance_orders(160, 3)
        self.assertEqual(self.sent[2]["resting"]["action"], "submit")
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="12", positionId="35"),
                dict(row, kind="position", id="35"),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual(
            self.sent[3]["resting"], dict(action="cancel", target="10", remaining="0.05")
        )
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_same_boundary_oco_resting_ack_waits_for_row_then_sends_market(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(oco=True, immediate=True, simultaneous=True)
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([c["side"] for c in self.sent], ["BUY", "SELL"])
        self.assertNotIn("resting", self.sent[1])
        self.assertEqual([i["oco_group"] for i in self.intents], ["range", "range"])

    async def test_same_boundary_oco_market_ack_allows_resting_until_a_fill(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        self.fills = []
        self.terminal = []
        await self.open_entries(
            oco=True, immediate=True, simultaneous=True, market_first=True, missed=True
        )
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([c["side"] for c in self.sent], ["SELL", "BUY"])
        self.assertEqual([i["oco_group"] for i in self.intents], ["range", "range"])
        resting = self.sent[1]["command_id"]
        await self.facts.put(
            [
                dict(
                    kind="order",
                    id="11",
                    clientOrderId=resting,
                    side="BUY",
                    instrumentId="7",
                    quantity="0.05",
                    price="101.75",
                    time=str(150 * MINUTE + 100),
                )
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[resting]["status"] == "accepted")
        self.assertEqual(len(self.sent), 2)
        await self.facts.put(
            [
                dict(
                    kind="deal",
                    id="55",
                    orderId="10",
                    positionId="35",
                    instrumentId="7",
                    side="SELL",
                    price="99",
                    quantity="0.02",
                    time=str(150 * MINUTE + 200),
                )
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(
            self.sent[2]["resting"], dict(action="cancel", target="11", remaining="0.05")
        )

    async def test_same_boundary_oco_lost_market_ack_waits_for_matching_accepted_order(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        self.lose_sell = True
        await self.open_entries(
            oco=True, immediate=True, simultaneous=True, market_first=True, missed=True
        )
        await self.expect_entry_refusal("Waiting for broker confirmation", prior=1)
        await self.facts.put(
            [
                dict(
                    kind="order",
                    id="10",
                    clientOrderId=self.sent[0]["command_id"],
                    side="SELL",
                    instrumentId="7",
                    quantity="0.05",
                    price="99",
                    time=str(150 * MINUTE + 100),
                )
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["resting"]["action"], "submit")

    async def test_same_boundary_oco_fill_preempts_resting_dispatch_during_reservation(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        self.fills = []
        self.release_reservation = asyncio.Event()
        try:
            await self.open_entries(
                oco=True, immediate=True, simultaneous=True, market_first=True, missed=True
            )
            await self.wait_for_demo(lambda: len(self.intents) == 2)
            await self.facts.put(
                [
                    dict(
                        kind="deal",
                        id="55",
                        orderId="10",
                        positionId="35",
                        instrumentId="7",
                        side="SELL",
                        price="99",
                        quantity="0.05",
                        time=str(150 * MINUTE + 100),
                    )
                ]
            )
            await self.wait_for_demo(
                lambda: any(
                    c.args[1].get("kind") == "deal" for c in self.redis.xadd.await_args_list
                )
            )
        finally:
            self.release_reservation.set()
        resting = self.intents[1]["command_id"]
        await self.wait_for_demo(
            lambda: self.outcomes.get(resting, {}).get("status") == "cancelled"
        )
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([f["deal_id"] for f in self.fills], ["55"])

    async def test_same_boundary_oco_market_leg_expires_while_awaiting_resting_readback(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(oco=True, immediate=True, simultaneous=True, missed=True)
        self.clock.time_ns.return_value = 151 * MINUTE * 1_000_000
        await self.facts.put(
            [
                dict(
                    kind="order",
                    id="10",
                    clientOrderId=self.sent[0]["command_id"],
                    side="BUY",
                    instrumentId="7",
                    quantity="0.05",
                    price="101.75",
                    time=str(151 * MINUTE),
                )
            ]
        )
        await self.expect_entry_refusal("Entry expired", prior=1)

    async def open_mixed_oco(self):
        self.fills = []
        self.terminal = []
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(oco=True, immediate=True)
        await self.advance_orders(155, 2)
        self.assertNotIn("resting", self.sent[1])
        self.assertEqual(
            [intent.get("oco_group") for intent in self.intents[:2]], ["range", "range"]
        )

    async def test_mixed_oco_partial_during_market_reservation_keeps_winning_remainder(self):
        self.config["execution"]["allowed_directions"] = "long_and_short"
        self.sell_admission = asyncio.Event()
        self.rejections = []
        try:
            await self.open_entries(oco=True, immediate=True)
            await self.advance_orders(155, 1)
            await self.wait_for_demo(lambda: len(self.intents) == 2)
            buy = self.sent[0]["command_id"]
            self.orders = [
                dict(
                    kind="order",
                    id="10",
                    instrumentId="7",
                    side="BUY",
                    price="101.75",
                    clientOrderId=buy,
                )
            ]
            await self.facts.put(self.partial_leg(0, 156))
            await self.wait_for_demo(lambda: self.outcomes[buy]["status"] == "partial")
        finally:
            self.sell_admission.set()
        await self.wait_for_demo(lambda: self.rejections)
        self.assertEqual(self.rejections[0]["status"], "cancelled")
        self.assertEqual(self.outcomes[buy]["remaining"], "0.03")
        self.assertEqual(len(self.sent), 1)

    async def test_mixed_oco_market_ack_waits_for_partial_fill_to_cancel(self):
        await self.open_mixed_oco()
        self.assertEqual(len(self.sent), 2)
        await self.facts.put(
            [
                dict(
                    kind="deal",
                    id="55",
                    orderId="11",
                    positionId="35",
                    instrumentId="7",
                    side="SELL",
                    price="99",
                    quantity="0.02",
                    time=str(156 * MINUTE),
                )
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(
            self.sent[2]["resting"], dict(action="cancel", target="10", remaining="0.05")
        )
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual(self.fills[0]["quantity"], "0.02")

    async def test_mixed_oco_market_rejection_cancels_resting_sibling(self):
        self.reject_sell = True
        await self.open_mixed_oco()
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "10")

    async def test_mixed_oco_market_fill_before_ack_cancels_resting_sibling(self):
        self.sell_response = asyncio.Event()
        try:
            await self.open_mixed_oco()
            await self.facts.put(
                [
                    dict(
                        kind="deal",
                        id="55",
                        orderId="11",
                        positionId="35",
                        instrumentId="7",
                        side="SELL",
                        clientOrderId=self.sent[1]["command_id"],
                        price="99",
                        quantity="0.05",
                        time=str(156 * MINUTE),
                    )
                ]
            )
            await self.wait_for_demo(lambda: len(self.sent) >= 3)
            self.assertEqual(self.sent[2]["resting"]["target"], "10")
        finally:
            self.sell_response.set()

    async def test_mixed_oco_restart_reconciles_market_deal_and_cancels_retained_order(self):
        await self.restart_entries(retained=True)
        self.fills = []
        trades = self.history[0]["trades"]
        trades[0]["oco_group"] = "range"
        market = dict(
            command_id=str(uuid4()),
            **CONFIRMATION,
            side="SELL",
            quantity="0.05",
            boundary_ms=150 * MINUTE,
            status="unknown",
            fills=[],
            oco_group="range",
        )
        trades.append(market)
        self.account["deals"] = [
            dict(
                self.active_entry,
                id="55",
                orderId="11",
                positionId="35",
                side="SELL",
                clientOrderId=market["command_id"],
            )
        ]
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.sent and self.fills)
            self.assertEqual([order["resting"]["target"] for order in self.sent], ["10"])
            self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])

    async def test_oco_restart_retains_partial_with_unsent_sibling(self):
        buy = await self.restart_entries(retained=True)
        trades = self.history[0]["trades"]
        trades[0]["oco_group"] = "pair"
        trades.append(
            dict(
                trades[0],
                command_id=str(uuid4()),
                entry="sell",
                side="SELL",
                status="cancelled",
                reason="Service restarted before dispatch",
                resting=dict(action="submit", kind="LIMIT", price="105"),
            )
        )
        deal = dict(self.active_entry, id="55", orderId="10", positionId="35", quantity="0.02")
        self.account.update(orders=[dict(self.active_entry, quantity="0.03")], deals=[deal])
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: buy in self.outcomes)
            self.assertEqual(self.outcomes[buy]["remaining"], "0.03")
            self.assertFalse(self.intents)
            self.assertFalse(self.sent)

    async def test_oco_retain_restart_recovers_deal_and_cancels_unknown_sibling_once(self):
        await self.check_retained_fill(0, "11", "0.05")

    async def test_oco_restart_buy_partial_keeps_buy_remainder(self):
        await self.check_retained_fill(0, "11", "0.02")

    async def test_oco_restart_sell_partial_keeps_sell_remainder(self):
        await self.check_retained_fill(1, "10", "0.02")

    async def check_retained_fill(self, leg, target, quantity):
        await self.restart_entries(retained=True)
        trades = self.history[0]["trades"]
        trades[0]["oco_group"] = "pair"
        sibling = dict(
            trades[0],
            entry="sell",
            side="SELL",
            command_id=str(uuid4()),
            resting=dict(action="submit", kind="STOP", price="95"),
        )
        trades.append(sibling)
        sell = dict(
            self.active_entry, id="11", side="SELL", price="95", clientOrderId=sibling["command_id"]
        )
        orders = [self.active_entry, sell]
        filled = orders[leg]
        identity = filled["clientOrderId"]
        deal = dict(filled, id="55", orderId=filled["id"], positionId="35", quantity=quantity)
        if quantity == "0.05":
            orders.pop(leg)
        else:
            orders[leg] = dict(filled, quantity="0.03")
        self.account.update(orders=orders, deals=[deal])
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.sent)
            self.assertEqual(self.outcomes[identity]["fills"][0]["deal_id"], "55")
            self.assertEqual(
                self.sent[0]["resting"], dict(action="cancel", target=target, remaining="0.05")
            )
            if quantity == "0.02":
                self.assertEqual(self.outcomes[identity]["remaining"], "0.03")
            self.assertEqual(self.intents[0]["execution_id"], CONFIRMATION["execution_id"])
            self.assertEqual(len(self.sent), 1)
            self.assertTrue(self.events.empty())

    async def test_oco_retention_still_enforces_sibling_after_stop(self):
        await self.open_pair()
        response = await self.client.post(
            self.path + "/stop", json=dict(CONFIRMATION, retain_entries=True)
        )
        response.raise_for_status()
        self.assertEqual(len(self.sent), 2)
        await self.facts.put(self.partial_leg(1, 152))
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "10")
        self.assertEqual(len(self.sent), 3)

    async def test_oco_default_stop_cancels_both(self):
        await self.open_pair()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual({c["resting"]["target"] for c in self.sent[2:]}, {"10", "11"})

    async def test_oco_rejection_cancels_the_accepted_leg(self):
        self.reject_sell = True
        await self.open_pair(rejected=True)
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "10")
        self.assertEqual(self.outcomes[self.sent[1]["command_id"]]["status"], "rejected")

    async def test_oco_lost_first_ack_waits_for_matching_order_then_places_other_leg(self):
        self.account.update(equity="25000", balance="25000", freeMargin="25000")
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(oco=True, unknown=True, missed=True)
        self.assertEqual(len(self.sent), 1)
        order = dict(
            kind="order",
            id="10",
            side="BUY",
            quantity="0.05",
            instrumentId="7",
            price="90250.01",
            time=str(150 * MINUTE + 100),
            clientOrderId=self.sent[0]["command_id"],
        )
        await self.facts.put([order])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        self.assertEqual([c["side"] for c in self.sent], ["BUY", "SELL"])

    async def test_oco_partial_during_sell_admission_keeps_buy_remainder(self):
        self.sell_admission = asyncio.Event()
        try:
            self.account.update(equity="25000", balance="25000", freeMargin="25000")
            self.config["execution"]["allowed_directions"] = "long_and_short"
            await self.open_entries(oco=True, missed=True)
            await self.wait_for_demo(lambda: len(self.intents) == 2)
            buy, sell = [intent["command_id"] for intent in self.intents]
            self.orders = [
                dict(
                    kind="order",
                    id="10",
                    instrumentId="7",
                    side="BUY",
                    price="90250.01",
                    clientOrderId=buy,
                )
            ]
            await self.facts.put(self.partial_leg(0, 152))
            await self.wait_for_demo(lambda: self.outcomes[buy]["status"] == "partial")
        finally:
            self.sell_admission.set()
        await self.wait_for_demo(
            lambda: self.outcomes.get(sell, {}).get("status") in {"cancelled", "rejected"}
        )
        self.assertEqual(self.outcomes[sell]["status"], "cancelled")
        self.assertNotIn("order_id", self.outcomes[sell])
        self.assertEqual(self.outcomes[buy]["remaining"], "0.03")
        self.assertEqual([command["command_id"] for command in self.sent], [buy])

    async def test_oco_partial_before_sell_rejection_cancels_buy_remainder(self):
        self.reject_sell = True
        await self.partial_before_sell_failure("rejected")
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(
            [command["resting"] for command in self.sent[2:]],
            [dict(action="cancel", target="10", remaining="0.03")],
        )

    async def test_oco_partial_before_lost_sell_reply_waits_for_sell_readback(self):
        self.lose_sell = True
        await self.partial_before_sell_failure("unknown")
        self.assertEqual(len(self.sent), 2)
        await self.facts.put(self.orders[1:])
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(
            [command["resting"] for command in self.sent[2:]],
            [dict(action="cancel", target="11", remaining="0.05")],
        )

    async def partial_before_sell_failure(self, expected):
        self.sell_response = asyncio.Event()
        try:
            await self.open_pair(rejected=True)
            buy, sell = [command["command_id"] for command in self.sent]
            await self.facts.put(self.partial_leg(0, 152))
            await self.wait_for_demo(lambda: self.outcomes[buy]["status"] == "partial")
        finally:
            self.sell_response.set()
        await self.wait_for_demo(lambda: self.outcomes[sell]["status"] == expected)

    async def test_oco_buy_partial_cancels_sell_before_sell_ack(self):
        await self.check_partial_before_sell_ack(0, "11")

    async def test_oco_sell_partial_cancels_buy_before_sell_ack(self):
        await self.check_partial_before_sell_ack(1, "10")

    async def check_partial_before_sell_ack(self, leg, target):
        self.sell_response = asyncio.Event()
        try:
            await self.open_pair()
            await self.facts.put(self.partial_leg(leg, 152))
            await self.wait_for_demo(lambda: len(self.sent) >= 3)
            self.assertEqual(
                [c["resting"] for c in self.sent[2:]],
                [dict(action="cancel", target=target, remaining="0.05")],
            )
            self.assertEqual(self.outcomes[self.sent[leg]["command_id"]]["remaining"], "0.03")
        finally:
            self.sell_response.set()

    async def test_oco_both_fills_recovered_together_cancel_remaining_quantities(self):
        await self.open_pair()
        await self.facts.put([*self.partial_leg(0, 152), *self.partial_leg(1, 159)])
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual(
            {(c["resting"]["target"], c["resting"]["remaining"]) for c in self.sent[2:]},
            {("10", "0.03"), ("11", "0.03")},
        )
        view = (
            (await self.client.get("/account?environment=demo&account_id=42"))
            .raise_for_status()
            .json()
        )
        self.assertEqual(
            {(p["side"], p["quantity"]) for p in view["positions"]},
            {("BUY", "0.02"), ("SELL", "0.02")},
        )

    async def test_oco_recovered_netted_reversal_is_flat_with_two_deals(self):
        await self.restart_entries(retained=True)
        trades = self.history[0]["trades"]
        trades[0].update(
            oco_group="pair", resting=dict(action="submit", kind="STOP", price="90250.01")
        )
        sibling = dict(
            trades[0],
            entry="sell",
            side="SELL",
            command_id=str(uuid4()),
            resting=dict(action="submit", kind="STOP", price="89749.99"),
        )
        trades.append(sibling)
        buy = dict(
            self.active_entry,
            id="55",
            orderId="10",
            positionId="35",
            price="90251",
            time=152 * MINUTE,
        )
        sell = dict(
            buy,
            id="56",
            orderId="11",
            side="SELL",
            price="89749",
            time=159 * MINUTE,
            clientOrderId=sibling["command_id"],
        )
        self.account.update(mode="NETTED", time=160 * MINUTE, orders=[], deals=[sell, buy])
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: len(self.outcomes) == 2)
            self.assertEqual(
                [self.outcomes[t["command_id"]]["fills"][0]["deal_id"] for t in trades],
                ["55", "56"],
            )
            view = (
                (await self.client.get("/account?environment=demo&account_id=42"))
                .raise_for_status()
                .json()
            )
            self.assertEqual(view["mode"], "NETTED")
            self.assertEqual(view["positions"], [])
            self.assertEqual({deal["id"] for deal in view["deals"]}, {"55", "56"})
            self.assertFalse(self.sent)

    async def test_oco_deal_precedes_the_updated_broker_order(self):
        await self.open_pair()
        deal, position, order = self.partial_leg(1, 152)
        await self.facts.put([deal])
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "10")
        self.assertEqual(self.outcomes[self.sent[1]["command_id"]]["remaining"], "0.03")
        await self.facts.put([position, order])
        await self.wait_for_demo(self.facts.empty)
        self.assertEqual(len(self.sent), 3)

    async def test_oco_terminal_executed_quantity_precedes_late_deal(self):
        await self.open_pair()
        response = await self.client.post(
            self.path + "/stop", json=dict(CONFIRMATION, retain_entries=True)
        )
        response.raise_for_status()
        await self.facts.put(
            [
                dict(
                    kind="removeOrder",
                    id="10",
                    status="cancelled",
                    executedQuantity="0.02",
                    time=str(153 * MINUTE),
                ),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "11")
        identity = self.sent[0]["command_id"]
        self.assertEqual(self.outcomes[identity]["fills"], [])
        await self.facts.put(self.partial_leg(0, 152)[:2])
        await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
        self.assertEqual(self.outcomes[identity]["fills"][0]["deal_id"], "55")
        self.assertEqual(len(self.sent), 3)

    async def open_range(self, *, private=False, schedule=None):
        self.tier_setup(False)
        self.config.update(
            strategy_id="opening_range_breakout",
            strategy_version=2,
            parameters=dict(start_time="08:00", end_time="08:30", close_time="15:00"),
        )
        self.config["execution"]["allowed_directions"] = "long_and_short"
        if schedule:
            self.config["execution"].update(daily_schedule=schedule, allowed_directions="long_only")
        if private:
            self.archive("opening_range_breakout")
            self.config.update(strategy_id="mine", strategy_version=1)
        archive = json.loads(Path(__file__).with_name("opening_range.json").read_text())
        self.bid, self.ask = "42028.0", "42028.1"
        self.day = archive["utc_midnight"]
        self.quotes = archive["crossings_ms_bid_ask_update_id"]
        self.opening = self.day + 510 * MINUTE
        self.cutoff = self.day + 900 * MINUTE
        self.started_ms = self.opening - MINUTE
        self.clock.time_ns.return_value = self.opening * 1_000_000
        self.account.update(
            equity="25000", balance="25000", freeMargin="25000", time=self.started_ms
        )
        self.formation = [
            dict(
                timestamp_ms=self.day + i * MINUTE,
                open=opening,
                high=high,
                low=low,
                close=close,
                volume=1,
            )
            for i, (opening, high, low, close) in enumerate(archive["bid_ohlc_from_0800"], 480)
        ]
        last = self.formation.pop()
        current = dict(
            t=str(self.started_ms),
            o=last["open"],
            h=last["high"],
            l=last["low"],
            c=last["close"],
            v=1,
        )
        self.redis.hgetall.return_value.update(current=json.dumps(current), previous=None)
        result = await self.client.post(self.path + "/start", json=dict(START, demo_orders=True))
        self.assertEqual(result.status_code, 200, result.text)
        await self.events.put([("510-0", dict(current, t=str(self.opening)))])
        expected = 1 if schedule else 2
        await self.wait_for_demo(lambda: len(self.sent) == expected)
        self.orders = [
            dict(
                kind="order",
                id=str(10 + i),
                instrumentId="7",
                quantity="0.05",
                clientOrderId=c["command_id"],
                side=c["side"],
                price=c["resting"]["price"],
                time=str(self.opening + 100),
            )
            for i, c in enumerate(self.sent)
        ]
        await self.facts.put(self.orders)
        await self.wait_for_demo(
            lambda: all(
                self.outcomes.get(o["clientOrderId"], {}).get("status") == "accepted"
                for o in self.orders
            )
        )

    async def test_opening_range_preserves_edges_and_expires_both_unfilled_stops(self):
        await self.open_range()
        self.assertEqual([c["side"] for c in self.sent], ["BUY", "SELL"])
        self.assertEqual(
            [c["resting"] for c in self.sent],
            [
                dict(
                    action="submit",
                    kind="STOP",
                    price="42121.91",
                    stop="41968.3",
                    expiry=self.cutoff,
                ),
                dict(
                    action="submit",
                    kind="STOP",
                    price="41968.29",
                    stop="42121.9",
                    expiry=self.cutoff,
                ),
            ],
        )
        await self.facts.put(
            [
                dict(kind="removeOrder", id=o["id"], status="expired", time=str(self.cutoff))
                for o in self.orders
            ]
        )
        await self.wait_for_demo(
            lambda: all(
                self.outcomes[o["clientOrderId"]]["status"] == "expired" for o in self.orders
            )
        )
        self.assertEqual(len(self.sent), 2)

    async def test_range_schedule_expires_entries_and_closes_outside_long_only_window(self):
        await self.open_range(
            schedule=dict(
                entry_start_minute_utc=510, last_entry_minute_utc=540, exit_minute_utc=555
            )
        )
        self.assertEqual(self.sent[0]["side"], "BUY")
        self.assertEqual(self.sent[0]["resting"]["expiry"], self.day + 540 * MINUTE)
        self.fills = []
        stamp = str(self.day + 530 * MINUTE)
        buy = dict(instrumentId="7", side="BUY", quantity="0.05", price="42122.1", time=stamp)
        await self.facts.put(
            [
                dict(kind="removeOrder", id="10", status="filled", time=stamp),
                dict(buy, kind="deal", id="55", orderId="10", positionId="35"),
                dict(buy, kind="position", id="35", stopLoss="41968.3"),
            ]
        )
        await self.range_open(self.day + 555 * MINUTE)
        await self.wait_for_demo(lambda: len(self.sent) >= 2)
        self.assertEqual((self.sent[1]["side"], self.sent[1]["close_id"]), ("SELL", "35"))

    async def test_position_limit_accepts_exact_target_and_preserves_reversals(self):
        self.config["execution"]["max_position_quantity"] = "0.05"
        await self.replay_demo(full_close=False)

    async def test_position_limit_blocks_excess_target_before_reservation(self):
        self.config["execution"].update(
            sizing=dict(mode="units", value="0.05", leverage="1"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
            max_position_quantity="0.049999999999999999999",
        )
        self.sent, self.intents = [], []
        self.facts = asyncio.Queue()
        request = dict(START, demo_orders=True)
        (await self.client.post(self.path + "/start", json=request)).raise_for_status()
        await self.events.put([("150-0", candle(150))])
        await self.expect_entry_refusal("Entry exceeds the maximum position quantity")

    async def test_position_limit_includes_same_side_pending_orders(self):
        self.config["execution"]["max_position_quantity"] = "0.09"
        await self.open_entries(group=True)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["quantity"], "0.05")

    async def test_daily_order_limit_cancels_the_remainder_after_a_partial_fill(self):
        self.config["execution"]["max_entries_per_day"] = 1
        await self.open_entries()
        fill = dict(
            instrumentId="7", side="BUY", quantity="0.02", price="101.75", time=str(151 * MINUTE)
        )
        await self.facts.put(
            [
                dict(fill, kind="deal", id="55", orderId="10", positionId="35"),
                dict(fill, kind="position", id="35"),
                dict(fill, kind="order", id="10", quantity="0.03"),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) >= 2)
        self.assertEqual(
            self.sent[1]["resting"], dict(action="cancel", target="10", remaining="0.03")
        )

    async def test_daily_order_limit_counts_saved_fills_before_dispatch(self):
        self.config["execution"]["max_entries_per_day"] = 1
        self.history.append(
            dict(
                execution_id=2,
                request_id=str(uuid4()),
                ended_ms=100 * MINUTE,
                trades=[dict(fills=[dict(deal_id="1", time=1)])],
            )
        )
        await self.open_entries(blocked=True)
        await self.expect_entry_refusal("Daily entry limit reached")

    async def test_resting_entry_before_schedule_is_consumed_without_submission(self):
        self.config["execution"]["daily_schedule"] = dict(
            entry_start_minute_utc=155, last_entry_minute_utc=165, exit_minute_utc=170
        )
        await self.open_entries(blocked=True)
        await self.expect_entry_refusal("Outside the UTC entry window")

    async def expect_entry_refusal(self, reason, prior=0):
        async with asyncio.timeout(3):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if bot.get("reason") == reason:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual((len(self.sent), len(self.intents)), (prior, prior))

    async def test_private_range_cancels_the_sibling_and_exits_at_cutoff(self):
        await self.submit_range_close(private=True)

    async def submit_range_close(self, **options):
        await self.open_range(**options)
        self.fills = []
        stamp = str(self.day + 31_828_394)
        buy = dict(instrumentId="7", side="BUY", quantity="0.05", price="42122.1", time=stamp)
        await self.facts.put(
            [
                dict(kind="removeOrder", id="10", status="filled", time=stamp),
                dict(buy, kind="deal", id="55", orderId="10", positionId="35"),
                dict(buy, kind="position", id="35", stopLoss="41968.3"),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(
            self.sent[2]["resting"], dict(action="cancel", target="11", remaining="0.05")
        )
        await self.facts.put(
            [dict(kind="removeOrder", id="11", status="cancelled", time=str(self.day + 31_828_490))]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.orders[1]["clientOrderId"]]["status"] == "cancelled"
        )
        await self.range_open(self.cutoff + 2 * MINUTE)
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        close = self.sent[3]
        self.assertEqual(
            (close["boundary_ms"], close["close_id"], close["side"], close["quantity"]),
            (self.cutoff + 2 * MINUTE, "35", "SELL", "0.05"),
        )
        return buy

    async def test_netted_partial_timed_close_preserves_only_unchanged_protection(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        buy = await self.submit_range_close()
        self.terminal = []
        stamp = self.cutoff + 2 * MINUTE + 100
        remaining = dict(
            buy, kind="position", id="35", quantity="0.03", stopLoss="41968.3", time=str(stamp)
        )
        await self.facts.put(
            [
                dict(
                    buy,
                    kind="deal",
                    id="56",
                    orderId="13",
                    positionId="35",
                    side="SELL",
                    quantity="0.02",
                    time=str(stamp),
                ),
                remaining,
            ]
        )
        await self.wait_for_demo(lambda: self.fills)
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], ["35"])
        await self.facts.put([dict(remaining, time=str(stamp + 1), stopLoss="41960")])
        await self.wait_for_demo(self.facts.empty)
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], [])
        self.assertIn("Manual", bot["reason"])
        self.assertEqual(len(self.sent), 4)

    async def test_netted_flat_readback_waits_for_timed_close_to_settle(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        buy = await self.submit_range_close()
        self.rejections = []
        stamp = self.cutoff + 2 * MINUTE + 100
        opening = dict(
            buy, id="55", symbol="BTCUSD", time=int(buy["time"]), orderId="10", positionId="35"
        )
        external = dict(opening, id="56", orderId="90", time=stamp, side="SELL")
        self.account.update(time=stamp + 1, positions=[], orders=[], deals=[external, opening])
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertIn("Manual", bot["reason"])
        rejected = dict(
            buy,
            symbol="BTCUSD",
            id="13",
            side="SELL",
            positionId="35",
            time=stamp + 2,
            status="ORDER_STATUS_REJECTED",
            executedQuantity="0",
        )
        self.account.update(time=stamp + 3, orderHistory=[rejected])
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.rejections)
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertNotIn("Manual", bot["reason"])
        self.assertEqual(len(self.sent), 4)

    async def test_opening_range_cancels_sell_and_closes_at_first_open_after_gap(self):
        buy = await self.submit_range_close()
        await self.facts.put(
            [
                dict(kind="removePosition", id="35", time=str(self.cutoff + 2 * MINUTE + 100)),
                dict(
                    buy,
                    kind="deal",
                    side="SELL",
                    id="56",
                    orderId="13",
                    positionId="35",
                    time=str(self.cutoff + 2 * MINUTE + 100),
                ),
            ]
        )
        await self.wait_for_demo(lambda: self.fills)
        self.assertEqual(self.fills[0]["deal_id"], "56")
        self.assertEqual(len(self.sent), 4)

    async def test_opening_range_rejoins_after_historical_reversal(self):
        await self.open_range()
        before_buy, breakout, before_sell, reversal = self.quotes
        buy, sell = [c["resting"] for c in self.sent]
        self.assertLess(before_buy[2], float(buy["price"]))
        self.assertGreaterEqual(breakout[2], float(buy["price"]))
        self.assertGreater(before_sell[1], float(buy["stop"]))
        self.assertLessEqual(reversal[1], float(buy["stop"]))
        self.assertLessEqual(reversal[1], float(sell["price"]))
        # The bid gaps through both levels on one update. Model the long
        # stop before the short entry, with no connection to cancel the latter.
        first = dict(
            id="55",
            orderId="10",
            positionId="35",
            instrumentId="7",
            symbol="BTCUSD",
            side="BUY",
            quantity="0.05",
            price=str(breakout[2]),
            time=self.day + breakout[0],
        )
        protection = dict(
            first,
            id="56",
            orderId="25",
            side="SELL",
            price=str(reversal[1]),
            time=self.day + reversal[0],
        )
        second = dict(protection, id="57", orderId="11", positionId="36")
        position = dict(
            id="36",
            side="SELL",
            instrumentId="7",
            symbol="BTCUSD",
            price=second["price"],
            quantity="0.05",
            time=second["time"],
            stopLoss="42121.9",
        )
        self.account.update(
            time=self.day + 32_880_028,
            session="rejoined",
            deals=[second, protection, first],
            positions=[position],
            positionUpdates={"36": second["time"]},
            protections={"36": dict(stopLoss="42121.9", takeProfit=None)},
        )
        self.redis.get.return_value = "rejoined"
        await self.facts.put([])
        await self.wait_for_demo(
            lambda: all(
                self.outcomes[o["clientOrderId"]]["status"] == "filled" for o in self.orders
            )
        )
        self.assertEqual(
            [self.outcomes[o["clientOrderId"]]["fills"][0]["deal_id"] for o in self.orders],
            ["55", "57"],
        )
        view = (
            (await self.client.get("/account?environment=demo&account_id=42"))
            .raise_for_status()
            .json()
        )
        self.assertEqual({d["id"] for d in view["deals"]}, {"55", "56", "57"})
        self.assertEqual(
            [(r["id"], r["side"], r["quantity"]) for r in view["positions"]],
            [("36", "SELL", "0.05")],
        )
        self.assertEqual(len(self.sent), 2)
        await self.range_open(self.cutoff, 41960)
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(
            (self.sent[2]["side"], self.sent[2]["close_id"], self.sent[2]["boundary_ms"]),
            ("BUY", "36", self.cutoff),
        )

    async def range_open(self, instant, price=42130):
        self.clock.time_ns.return_value = instant * 1_000_000
        row = dict(t=str(instant), o=price, h=price, l=price, c=price, v=1)
        self.redis.hgetall.return_value.update(current=json.dumps(row), cursor="920-0")
        await self.events.put([("920-0", row)])

    async def open_pair(self, rejected=False):
        self.account.update(equity="25000", balance="25000", freeMargin="25000")
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(oco=True, missed=True)
        await self.wait_for_demo(lambda: len(self.sent) >= 2)
        self.assertEqual([i["oco_group"] for i in self.intents[:2]], ["range", "range"])
        self.assertEqual(
            [c["resting"] for c in self.sent[:2]],
            [
                dict(action="submit", kind="STOP", price="90250.01"),
                dict(action="submit", kind="STOP", price="89749.99"),
            ],
        )
        self.orders = [
            dict(
                kind="order",
                id=str(10 + i),
                instrumentId="7",
                quantity="0.05",
                clientOrderId=c["command_id"],
                side=c["side"],
                price=c["resting"]["price"],
                time=str(150 * MINUTE + 100),
            )
            for i, c in enumerate(self.sent[:2])
        ]
        if rejected:
            await self.facts.put(self.orders[:1])
            return
        await self.facts.put(self.orders)
        await self.wait_for_demo(
            lambda: all(
                self.outcomes.get(row["clientOrderId"], {}).get("status") == "accepted"
                for row in self.orders
            )
        )

    def partial_leg(self, leg, minute):
        order = self.orders[leg]
        row = dict(
            instrumentId="7",
            side=order["side"],
            quantity="0.02",
            time=str(minute * MINUTE),
            price="90251" if not leg else "89749",
        )
        return [
            dict(row, kind="deal", id=str(55 + leg), orderId=order["id"], positionId=str(35 + leg)),
            dict(row, kind="position", id=str(35 + leg)),
            dict(order, quantity="0.03", time=row["time"]),
        ]

    async def test_oco_partial_cancels_only_sibling_then_late_reversal_cancels_both(self):
        await self.open_pair()
        touch = dict(candle(151), o=90238, h=90250.01, l=90222, c=90243)
        await self.events.put([("151-0", touch)])
        await self.wait_for_demo(self.events.empty)
        self.assertEqual(len(self.sent), 2)
        await self.facts.put(self.partial_leg(0, 152))
        await self.wait_for_demo(lambda: len(self.sent) >= 3)
        self.assertEqual(
            self.sent[2]["resting"], dict(action="cancel", target="11", remaining="0.05")
        )
        await self.facts.put(self.partial_leg(1, 159))
        await self.wait_for_demo(lambda: len(self.sent) >= 4)
        self.assertEqual(
            self.sent[3]["resting"], dict(action="cancel", target="10", remaining="0.03")
        )
        self.assertEqual(
            [self.outcomes[c["command_id"]]["fills"][0]["deal_id"] for c in self.sent[:2]],
            ["55", "56"],
        )
        self.assertEqual(len(self.sent), 4)

    def tier_setup(self, declared):
        self.config.update(
            strategy_id="tier_test",
            strategy_version=1,
            execution_mode="orders",
            parameters=dict(declared=declared),
        )
        self.config["execution"].update(
            sizing=dict(mode="units", value="0.05", leverage="1"),
            stop_loss=dict(mode="strategy"),
            take_profit=dict(mode="strategy"),
        )
        self.intents = []
        self.sent = []
        self.outcomes = {}
        self.facts = asyncio.Queue()
        self.entry_result = None
        self.minute = 149

    async def test_review_explains_why_native_tiers_block_start(self):
        self.tier_setup(True)
        draft = dict(self.config, name="Tiers", instrument_id="7")
        del draft["symbol"], draft["execution_mode"]
        result = await self.client.post("/bots/demo/42/preview", json=draft)
        review = result.raise_for_status().json()
        self.assertIn("Native take-profit tiers", review["start_restriction"])
        self.config.update(review["configuration"])
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["start_restriction"], review["start_restriction"])

    async def test_declared_native_tiers_block_start_before_recording_a_run(self):
        self.tier_setup(True)
        result = await self.client.post(self.path + "/start", json=dict(START, demo_orders=True))
        self.assertEqual(result.status_code, 409, result.text)
        self.assertIn("Native take-profit tiers", result.json()["detail"])
        self.assertFalse(self.history)
        self.assertFalse(self.intents)

    async def test_dynamic_native_tiers_withhold_the_entire_entry_decision(self):
        self.tier_setup(False)
        (
            await self.client.post(self.path + "/start", json=dict(START, demo_orders=True))
        ).raise_for_status()
        await self.advance_orders(150, 0)
        async with asyncio.timeout(4):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if self.sent or "Native take-profit tiers" in bot.get("reason", ""):
                    break
                await asyncio.sleep(0.01)
        self.assertFalse(self.intents)
        self.assertFalse(self.sent)
        self.assertIn("entire position", bot["reason"])
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_netted_reconnect_keeps_native_exit_but_hands_off_external_reduction(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        await self.open_demo(stop="1.20")
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        position = dict(self.row, stopLoss="100", symbol="BTCUSD", time=150 * MINUTE)
        opening = dict(self.fill, symbol="BTCUSD", time=150 * MINUTE)
        deals = [opening]
        self.account.update(time=151 * MINUTE, positions=[position], deals=deals)
        (await self.client.get(refresh)).raise_for_status()
        await self.wait_for_demo(lambda: self.fills)
        for minute, quantity, order in [(152, "0.04", "11"), (153, "0.03", "12")]:
            exit_fill = dict(
                opening,
                id=order,
                orderId=order,
                time=minute * MINUTE,
                price="100",
                quantity="0.01",
                side="SELL",
            )
            if order == "11":
                exit_fill.update(protectionExit="1")
            deals.insert(0, exit_fill)
            self.account.update(
                time=minute * MINUTE,
                positions=[dict(position, quantity=quantity)],
                positionUpdates={"35": minute * MINUTE},
            )
            (await self.client.get(refresh)).raise_for_status()
            [bot] = (await self.client.get("/bots/demo/42")).json()
            self.assertEqual(bot["managed_positions"], ["35"] if order == "11" else [])
        self.assertIn("Manual", bot["reason"])
        self.account.update(time=154 * MINUTE, positions=[])
        (await self.client.get(refresh)).raise_for_status()
        await self.next_crossover()
        self.assertIsNone(self.sent[1]["close_id"])
        self.assertEqual(self.sent[1]["side"], "SELL")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_netted_external_order_cleared_in_one_batch_skips_delayed_replacement(self):
        await self.check_external_order_clearance(reconnect=False)

    async def test_netted_external_order_cleared_during_reconnect_skips_delayed_replacement(self):
        await self.check_external_order_clearance(reconnect=True)

    async def check_external_order_clearance(self, reconnect):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        await self.open_entries(replace=True)
        order = dict(
            id="90",
            instrumentId="7",
            side="SELL",
            quantity="0.05",
            price="105",
            symbol="BTCUSD",
            time=154 * MINUTE,
        )
        cleared = 155 * MINUTE + 10
        self.clock.time_ns.return_value = cleared * 1_000_000
        removal = dict(kind="removeOrder", id="90", time=str(cleared), status="cancelled")
        if reconnect:
            own = dict(
                order, id="10", side="BUY", price="101.75", clientOrderId=self.sent[0]["command_id"]
            )
            self.account.update(time=154 * MINUTE, orders=[own, order])
            self.redis.xrange.return_value.append(("11-0", removal))
            refresh = "/account?refresh=true&environment=demo&account_id=42"
            (await self.client.get(refresh)).raise_for_status()
        else:
            await self.facts.put([dict(order, kind="order", time=str(order["time"])), removal])
            await self.wait_for_change("removeOrder")
        await self.check_delayed_replacement(cleared)

    async def test_netted_snapshot_position_removed_during_replay_expires_earlier_signals(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        await self.open_entries(replace=True)
        await self.facts.put(
            [dict(kind="removeOrder", id="10", time=str(151 * MINUTE), status="cancelled")]
        )
        identity = self.sent[0]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        position = dict(
            id="90",
            instrumentId="7",
            side="SELL",
            quantity="0.05",
            price="105",
            symbol="BTCUSD",
            time=154 * MINUTE,
        )
        self.account.update(time=154 * MINUTE, positions=[position])
        cleared = 155 * MINUTE + 10
        self.clock.time_ns.return_value = cleared * 1_000_000
        self.redis.xrange.return_value.append(
            ("11-0", dict(kind="removePosition", id="90", time=str(cleared)))
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        (await self.client.get(refresh)).raise_for_status()
        await self.check_delayed_replacement(cleared)

    async def check_delayed_replacement(self, cleared):
        await self.advance_orders(156, 1)
        self.clock.time_ns.return_value = cleared * 1_000_000
        await self.wait_for_demo(self.events.empty)
        await self.advance_orders(160, 2)
        self.assertEqual([intent["entry"] for intent in self.intents], ["buy", "other"])
        self.assertEqual(self.sent[-1]["boundary_ms"], 160 * MINUTE)
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual([command["order_id"] for command in bot["commands"]], ["buy", "other"])
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_netted_reservation_expires_across_a_competing_trade(self):
        self.account.update(mode="NETTED")
        row = dict(
            id="90",
            side="SELL",
            quantity="0.05",
            symbol="BTCUSD",
            price="105",
            instrumentId="7",
            time=149 * MINUTE,
        )
        self.account.update(orders=[row])
        response = await self.client.post(self.path + "/start", json=START)
        self.assertEqual(response.status_code, 403)
        self.assertIn("no pending orders", response.json()["detail"])
        self.assertFalse(self.history)
        self.account.update(orders=[dict(row, instrumentId="8")], session="next")
        self.redis.get.return_value = "next"
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        self.release_reservation = asyncio.Event()
        await self.open_entries(replace=True, blocked=True)
        await self.wait_for_demo(lambda: self.intents)
        await self.facts.put([dict(row, kind="position", id="91", time=str(151 * MINUTE))])
        await self.wait_for_change("position")
        await self.facts.put([dict(kind="removePosition", id="91", time=str(152 * MINUTE))])
        await self.wait_for_change("removePosition")
        self.release_reservation.set()
        identity = self.intents[0]["command_id"]
        await self.wait_for_demo(lambda: self.sent or self.outcomes.get(identity, {}).get("reason"))
        self.assertFalse(self.sent)
        self.assertEqual(self.outcomes[identity]["status"], "rejected")
        await self.advance_orders(155, 1)
        self.assertEqual(self.intents[1]["entry"], "successor")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def wait_for_change(self, kind):
        await self.wait_for_demo(
            lambda: any(
                call.args[1].get("kind") == kind for call in self.redis.xadd.await_args_list
            )
        )

    async def test_netted_handoff_cancels_only_confirmed_entry_during_submit(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        self.delayed = asyncio.Event()
        try:
            await self.open_entries(group=True)
            row = dict(
                instrumentId="7",
                price="101.75",
                side="BUY",
                quantity="0.05",
                time=str(151 * MINUTE),
            )
            await self.facts.put(
                [
                    dict(row, kind="order", id="89", clientOrderId="earlier"),
                    dict(row, kind="position", id="90"),
                ]
            )
            await self.wait_for_demo(lambda: len(self.sent) == 2)
            self.assertEqual(self.sent[1]["resting"]["target"], "10")
            await self.cancelled()
        finally:
            self.delayed.set()
        await self.wait_for_demo(
            lambda: self.outcomes.get(self.sent[1]["command_id"], {}).get("status") == "cancelled"
        )
        self.assertEqual(len(self.sent), 2)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_netted_late_fill_after_handoff_cancels_the_new_entry(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        await self.open_entries(replace=True)
        identity = self.sent[0]["command_id"]
        row = dict(
            instrumentId="7", price="101.75", side="SELL", quantity="0.05", time=str(151 * MINUTE)
        )
        await self.facts.put([dict(row, kind="position", id="80")])
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        await self.facts.put(
            [
                dict(kind="removeOrder", id="10", time=str(152 * MINUTE), status="cancelled"),
                dict(kind="removePosition", id="80", time=str(152 * MINUTE)),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        await self.advance_orders(155, 3)
        latest = dict(row, side="BUY", time=str(156 * MINUTE))
        await self.facts.put(
            [
                dict(latest, kind="order", id="12"),
                dict(latest, kind="deal", id="55", orderId="10", positionId="35"),
                dict(latest, kind="position", id="35"),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["fills"])
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertIn("Manual", bot["reason"])
        self.assertEqual(bot["managed_positions"], [])
        await self.wait_for_demo(lambda: len(self.sent) == 4)
        self.assertEqual(self.sent[-1]["resting"]["target"], "12")
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def test_netted_demo_readiness_is_specific_to_the_saved_account_and_instrument(self):
        self.account.update(mode="NETTED")
        self.config["execution"].update(
            sizing=dict(mode="units", leverage="1", value="0.05"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        for pair in (("42", "8"), ("43", "7"), ("42", "7")):
            with patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {pair}):
                [bot] = (await self.client.get("/bots/demo/42")).json()
                self.assertTrue(bot["demo_orders"])
                self.assertEqual(bot.get("netted_verified", False), pair == ("42", "7"))

    async def filled_netted_entry(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        await self.open_entries(group=True, unknown=True)
        row = dict(
            instrumentId="7", side="BUY", quantity="0.05", time=str(151 * MINUTE), price="101.75"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(kind="removeOrder", id="10", time=row["time"]),
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "filled"
        )
        return dict(row, kind="position", id="35")

    async def test_netted_external_order_invalidates_reserved_protection(self):
        row = await self.filled_netted_entry()
        self.release_reservation = asyncio.Event()
        try:
            await self.advance_orders(165, 1)
            await self.wait_for_demo(lambda: len(self.intents) == 2)
            self.assertEqual(self.intents[1]["resting"]["action"], "protect")
            await self.facts.put(
                [
                    dict(row, kind="order", id="90", time=str(166 * MINUTE)),
                    dict(kind="removeOrder", id="90", time=str(167 * MINUTE)),
                ]
            )
            await self.wait_for_demo(
                lambda: any(
                    c.args[1].get("kind") == "removeOrder" and c.args[1]["id"] == "90"
                    for c in self.redis.xadd.await_args_list
                )
            )
        finally:
            self.release_reservation.set()
        identity = self.intents[1]["command_id"]
        await self.wait_for_demo(
            lambda: self.outcomes.get(identity, {}).get("reason") or len(self.sent) > 1
        )
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.outcomes[identity]["status"], "rejected")
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], ["35"])

    async def test_netted_external_stop_removed_in_same_batch_still_hands_off(self):
        row = await self.filled_netted_entry()
        await self.facts.put(
            [
                dict(row, time=str(152 * MINUTE), stopLoss="99.75"),
                dict(row, time=str(153 * MINUTE)),
            ]
        )
        await self.wait_for_demo(
            lambda: any(
                c.args[1].get("stopLoss") == "99.75" for c in self.redis.xadd.await_args_list
            )
        )
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], [])
        self.assertIn("Manual", bot["reason"])

    async def early_netted_stop(self, stop):
        row = await self.filled_netted_entry()
        self.delayed = asyncio.Event()
        try:
            await self.advance_orders(165, 2)
            self.assertEqual(self.sent[1]["resting"]["action"], "protect")
            await self.facts.put([dict(row, stopLoss=stop, time=str(166 * MINUTE))])
            await self.wait_for_demo(
                lambda: any(
                    c.args[1].get("stopLoss") == stop for c in self.redis.xadd.await_args_list
                )
            )
            [bot] = (await self.client.get("/bots/demo/42")).json()
            return bot["managed_positions"]
        finally:
            self.delayed.set()

    async def test_netted_stop_readback_before_response_preserves_management(self):
        self.assertEqual(await self.early_netted_stop("99.750"), ["35"])
        identity = self.sent[1]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "accepted")
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], ["35"])

    async def test_netted_unrelated_stop_before_response_hands_off(self):
        self.assertEqual(await self.early_netted_stop("99.70"), [])

    async def test_netted_rejected_stop_cannot_explain_early_matching_change(self):
        self.reject_protection = True
        await self.early_netted_stop("99.750")
        identity = self.sent[1]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "rejected")
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], [])
        self.assertIn("Manual", bot["reason"])

    async def test_netted_protection_change_hands_off_until_flat_and_settled(self):
        self.account.update(mode="NETTED")
        self.enterContext(
            patch(
                "live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")}, create=True
            )
        )
        await self.open_entries(replace=True)
        identity = self.sent[0]["command_id"]
        row = dict(
            instrumentId="7", price="101.75", side="BUY", quantity="0.02", time=str(151 * MINUTE)
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35"),
                dict(row, kind="order", id="10", quantity="0.03"),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "partial")
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertEqual(bot["managed_positions"], ["35"])
        self.assertNotIn("flat", bot["reason"])
        self.delayed = asyncio.Event()
        try:
            changed = dict(row, kind="position", id="35", time=str(152 * MINUTE), stopLoss="92")
            await self.facts.put([changed, dict(row, kind="order", id="90")])
            await self.wait_for_demo(lambda: len(self.sent) == 2)
            self.assertEqual(
                self.sent[-1]["resting"], dict(action="cancel", target="10", remaining="0.03")
            )
            later = dict(row, time=str(153 * MINUTE), quantity="0.01")
            await self.facts.put(
                [
                    dict(later, kind="deal", id="56", orderId="10", positionId="35"),
                    dict(changed, time=later["time"], quantity="0.03"),
                    dict(later, kind="order", id="10", quantity="0.02"),
                ]
            )
            await self.wait_for_demo(lambda: len(self.outcomes[identity]["fills"]) == 2)
            [bot] = (await self.client.get("/bots/demo/42")).json()
            self.assertEqual(bot["managed_positions"], [])
            self.assertIn("Manual", bot["reason"])
            self.assertIsNone(bot["history"][0]["ended_ms"])
            await self.facts.put(
                [
                    dict(kind="removePosition", id="35", time=str(154 * MINUTE)),
                    dict(kind="removeOrder", id="10", status="cancelled", time=str(154 * MINUTE)),
                ]
            )
            await self.advance_orders(155, 2)
            await self.wait_for_demo(self.events.empty)
        finally:
            self.delayed.set()
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "cancelled")
        await self.facts.put([dict(kind="removeOrder", id="90", time=str(156 * MINUTE))])
        await self.advance_orders(160, 3)
        self.assertEqual(self.intents[2]["entry"], "other")
        self.assertEqual(len(self.sent), 3)
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()

    async def restore_market_position(self, minute, stop):
        row = dict(
            instrumentId="7",
            symbol="BTCUSD",
            side="BUY",
            quantity="0.05",
            price="100",
            time=150 * MINUTE,
        )
        self.account.update(
            time=minute * MINUTE,
            positions=[dict(row, id="35")],
            positionUpdates={"35": minute * MINUTE},
            protections={"35": dict(stopLoss=stop, takeProfit=None)},
            deals=[dict(row, id="55", orderId="10", positionId="35")],
        )
        refresh = "/account?refresh=true&environment=demo&account_id=42"
        snapshot = (await self.client.get(refresh)).raise_for_status().json()
        self.assertFalse(snapshot["stale"])
        await self.wait_for_demo(lambda: self.fills)

    async def test_market_readback_holds_entry_until_missing_and_wrong_stops_are_restored(self):
        self.fills = []
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, amend=True)
        await self.restore_market_position(151, None)
        await self.expect_entry_refusal("Stop-loss missing", prior=1)
        await self.restore_market_position(153, "91")
        await self.expect_entry_refusal("Stop-loss differs from requested price 90.00", prior=1)
        await self.advance_orders(160, 1)
        async with asyncio.timeout(3):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if len(bot["commands"]) == 3:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(len(self.intents), 1)
        await self.restore_market_position(161, "90")
        await self.advance_orders(165, 2)
        self.assertEqual([o["boundary_ms"] for o in self.sent], [150 * MINUTE, 165 * MINUTE])

    async def test_market_readback_uses_the_confirmed_amended_stop_after_reconnect(self):
        self.fills = []
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, amend=True)
        await self.restore_market_position(151, "90")
        await self.advance_orders(155, 2)
        request = self.sent[1]
        self.assertEqual(request["resting"]["stop"], "95")
        await self.restore_market_position(156, "95")
        await self.wait_for_demo(
            lambda: self.outcomes[request["command_id"]]["status"] == "accepted"
        )
        await self.restore_market_position(157, "90")
        await self.expect_entry_refusal("Stop-loss differs from requested price 95", prior=2)
        await self.restore_market_position(158, "95")
        await self.advance_orders(160, 3)
        self.assertEqual(self.sent[2]["boundary_ms"], 160 * MINUTE)

    async def test_market_readback_waits_for_pending_amendment_before_new_entry(self):
        self.fills = []
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, amend=True)
        await self.restore_market_position(151, "90")
        await self.advance_orders(155, 2)
        identity = self.sent[1]["command_id"]
        await self.restore_market_position(156, "90")
        await self.advance_orders(160, 2)
        await self.expect_entry_refusal("Waiting for broker confirmation", prior=2)
        await self.restore_market_position(161, "95")
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "accepted")
        await self.advance_orders(165, 3)
        self.assertEqual(self.sent[2]["boundary_ms"], 165 * MINUTE)

    async def test_market_readback_preserves_the_original_stop_after_rejection(self):
        self.fills = []
        self.reject_protection = True
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, amend=True)
        await self.restore_market_position(151, "90")
        await self.advance_orders(155, 2)
        identity = self.sent[1]["command_id"]
        await self.wait_for_demo(lambda: self.outcomes[identity]["status"] == "rejected")
        await self.restore_market_position(156, "95")
        await self.expect_entry_refusal("Stop-loss differs from requested price 90.00", prior=2)
        await self.restore_market_position(158, "90")
        await self.advance_orders(160, 3)
        self.assertEqual(self.sent[2]["boundary_ms"], 160 * MINUTE)

    async def test_immediate_entry_uses_configured_units_and_correlated_protection(self):
        await self.open_entries(missed=True, exit_side="SELL", immediate=True)
        [order] = self.sent
        self.assertNotIn("resting", order)
        self.assertEqual(order["side"], "BUY")
        self.assertEqual(order["quantity"], "0.05")
        self.assertEqual(order["stop_distance"], "10.00")
        self.assertEqual(self.intents[0]["command_id"], order["command_id"])
        self.assertIn("equity", self.intents[0])

    async def open_reduction_slot(self, **options):
        self.config["execution"].update(
            allowed_directions="long_only",
            daily_schedule=dict(
                entry_start_minute_utc=145, last_entry_minute_utc=160, exit_minute_utc=170
            ),
        )
        self.fills = []
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, **options)
        await self.restore_market_position(151, "90")
        await self.advance_orders(155, 2)
        await self.facts.put(
            [
                dict(
                    kind="order",
                    id="11",
                    instrumentId="7",
                    price="99",
                    side="BUY",
                    quantity="0.05",
                    clientOrderId=self.sent[1]["command_id"],
                    time=str(155 * MINUTE),
                )
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[1]["command_id"]]["status"] == "accepted"
        )
        await self.advance_orders(160, 2)

    async def test_flat_only_reduction_leaves_the_group_working_with_an_open_position(self):
        await self.open_reduction_slot(replace=True, flat_only=True)
        async with asyncio.timeout(4):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if len(bot["commands"]) >= 3:
                    break
                await asyncio.sleep(0.01)
        await self.advance_orders(165, 3)
        self.assertEqual(self.sent[2]["boundary_ms"], 165 * MINUTE)
        self.assertEqual(self.sent[2]["resting"]["target"], "11")

    async def test_flat_only_reduction_update_withdraws_old_order_without_closing(self):
        await self.open_reduction_slot(replace=True, update=True, flat_only=True)
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "11")
        await self.facts.put(
            [
                dict(kind="removeOrder", id="11", status="cancelled", time=str(160 * MINUTE + 2)),
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[2]["command_id"]]["status"] == "cancelled"
        )
        self.assertEqual(len(self.intents), 3)

    async def test_reduction_replacement_waits_for_cancellation_and_resizes(self):
        await self.open_reduction_slot(replace=True)
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2].get("resting", {}).get("target"), "11")
        await self.facts.put(
            [
                dict(
                    kind="position",
                    id="35",
                    instrumentId="7",
                    price="100",
                    side="BUY",
                    quantity="0.01",
                    stopLoss="90",
                    time=str(160 * MINUTE + 1),
                ),
                dict(kind="removeOrder", id="11", status="cancelled", time=str(160 * MINUTE + 2)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 4)
        self.assertEqual(self.sent[3]["close_id"], "35")
        self.assertEqual(self.sent[3]["quantity"], "0.01")
        self.assertEqual(self.intents[3]["position_quantity"], "0.01")

    async def test_reduction_update_rechecks_management_after_cancellation(self):
        await self.open_reduction_slot(replace=True, update=True)
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "11")
        await self.facts.put(
            [
                dict(kind="removePosition", id="35", time=str(160 * MINUTE + 1)),
                dict(kind="removeOrder", id="11", status="cancelled", time=str(160 * MINUTE + 2)),
            ]
        )
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[2]["command_id"]]["status"] == "cancelled"
        )
        self.assertEqual(len(self.intents), 3)

    async def test_reduction_update_closes_after_cutoff_only_after_cancellation(self):
        await self.open_reduction_slot(replace=True, update=True)
        await self.wait_for_demo(lambda: len(self.sent) == 3)
        self.assertEqual(self.sent[2]["resting"]["target"], "11")
        await self.facts.put(
            [
                dict(kind="removeOrder", id="11", status="cancelled", time=str(160 * MINUTE + 2)),
            ]
        )
        await self.wait_for_demo(lambda: len(self.sent) == 4)
        self.assertEqual(self.sent[3]["close_id"], "35")
        self.assertEqual(self.sent[3]["quantity"], "0.02")

    async def test_immediate_reduction_keeps_the_remainder_after_entry_cutoff(self):
        self.config["execution"].update(
            max_entries_per_day=1,
            allowed_directions="long_only",
            daily_schedule=dict(
                entry_start_minute_utc=145, last_entry_minute_utc=155, exit_minute_utc=170
            ),
        )
        self.fills = []
        await self.open_entries(missed=True, exit_side="SELL", immediate=True)
        row = dict(
            instrumentId="7", side="BUY", quantity="0.05", time=str(151 * MINUTE), price="100"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35", stopLoss="90"),
                dict(row, kind="position", id="36"),
            ]
        )
        await self.wait_for_demo(lambda: self.fills)
        await self.advance_orders(155, 2)
        close = self.sent[1]
        self.assertEqual(
            (close["close_id"], close["side"], close["quantity"]), ("35", "SELL", "0.02")
        )
        self.assertEqual(self.intents[1]["position_quantity"], "0.05")
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        row.update(time=str(156 * MINUTE))
        await self.facts.put(
            [
                dict(
                    row,
                    kind="deal",
                    id="56",
                    side="SELL",
                    orderId="11",
                    positionId="35",
                    quantity="0.02",
                ),
                dict(row, kind="position", id="35", quantity="0.03", stopLoss="90"),
            ]
        )
        await self.wait_for_demo(lambda: len(self.fills) == 2)
        self.assertEqual(self.fills[1]["deal_id"], "56")
        self.assertEqual(len(self.sent), 2)

    async def test_immediate_cover_resizes_after_interference_before_dispatch(self):
        self.config["execution"]["allowed_directions"] = "short_only"
        self.fills = []
        await self.open_entries(missed=True, exit_side="BUY", immediate=True)
        row = dict(
            instrumentId="7", side="SELL", quantity="0.05", time=str(151 * MINUTE), price="100"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35", stopLoss="110"),
            ]
        )
        await self.wait_for_demo(lambda: self.fills)
        self.release_close = asyncio.Event()
        await self.advance_orders(155, 1)
        await self.wait_for_demo(lambda: len(self.intents) == 2)
        await self.facts.put(
            [
                dict(
                    row,
                    kind="position",
                    id="35",
                    stopLoss="110",
                    quantity="0.01",
                    time=str(156 * MINUTE),
                )
            ]
        )
        async with asyncio.timeout(3):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if bot["open_positions"][0]["quantity"] == "0.01":
                    break
                await asyncio.sleep(0.01)
        self.release_close.set()
        await self.wait_for_demo(lambda: len(self.sent) == 2)
        close = self.sent[1]
        self.assertEqual(
            (close["close_id"], close["side"], close["quantity"]), ("35", "BUY", "0.01")
        )
        self.assertEqual(close["position_quantity"], "0.01")
        self.assertEqual(close["command_id"], self.intents[1]["command_id"])
        self.assertEqual(self.intents[2]["reserved_quantity"], "0.02")

    async def test_immediate_reduction_rejoins_the_residual_without_repeating_the_close(self):
        trade = dict(
            command_id=str(uuid4()),
            side="SELL",
            close_id="35",
            order_id="11",
            status="unknown",
            quantity="0.02",
            position_quantity="0.05",
            boundary_ms=150 * MINUTE,
            fills=[],
        )
        self.history.append(
            dict(**CONFIRMATION, **START, started_ms=self.started_ms, ended_ms=None, trades=[trade])
        )
        row = dict(time=150 * MINUTE, instrumentId="7", symbol="BTCUSD", price="100")
        self.account.update(
            time=151 * MINUTE,
            positions=[dict(row, id="35", side="BUY", quantity="0.03")],
            deals=[dict(row, id="55", positionId="35", side="SELL", quantity="0.02", orderId="11")],
        )
        self.sent, self.fills = [], []
        async with self.app.router.lifespan_context(self.app):
            await self.wait_for_demo(lambda: self.fills)
            self.assertEqual([fill["deal_id"] for fill in self.fills], ["55"])
            self.assertEqual(self.sent, [])

    async def test_immediate_entry_honors_the_position_cap_before_reservation(self):
        self.config["execution"]["max_position_quantity"] = "0.04"
        await self.open_entries(blocked=True, exit_side="SELL", immediate=True)
        await self.expect_entry_refusal("Entry exceeds the maximum position quantity")

    async def test_immediate_entry_holds_a_second_order_until_exposure_is_known(self):
        self.config["execution"]["max_position_quantity"] = "0.05"
        await self.open_entries(missed=True, exit_side="SELL", immediate=True, mixed=True)
        async with asyncio.timeout(3):
            while len(self.intents) == 1:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if bot.get("reason") == "Waiting for broker confirmation":
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(len(self.intents), 1)
        self.assertNotIn("resting", self.sent[0])

    async def test_unplaced_sell_limit_after_partial_fill_and_manual_reduction(self):
        await self.check_unplaced_exit("BUY", "SELL", "105")

    async def test_unplaced_cover_after_partial_fill_and_manual_reduction(self):
        await self.check_unplaced_exit("SELL", "BUY", "95")

    async def check_unplaced_exit(self, opening, closing, limit):
        self.account.update(balance="2000", equity="2000", freeMargin="2000")
        self.config["execution"]["allowed_directions"] = "long_and_short"
        await self.open_entries(units="10", missed=True, exit_side=closing)
        order = self.sent[0]
        self.assertEqual(order["side"], opening)
        row = dict(
            instrumentId="7", side=opening, quantity="6", time=str(151 * MINUTE), price="100"
        )
        await self.facts.put(
            [
                dict(row, kind="deal", id="55", orderId="10", positionId="35"),
                dict(row, kind="position", id="35", stopLoss=order["resting"]["stop"]),
                dict(row, kind="order", id="10", quantity="4", clientOrderId=order["command_id"]),
            ]
        )
        await self.wait_for_demo(lambda: self.outcomes[order["command_id"]]["status"] == "partial")
        await self.facts.put(
            [
                dict(
                    row,
                    kind="position",
                    id="35",
                    quantity="4",
                    time=str(152 * MINUTE),
                    stopLoss=order["resting"]["stop"],
                ),
            ]
        )
        await self.advance_orders(155, 1)
        async with asyncio.timeout(4):
            while True:
                [bot] = (await self.client.get("/bots/demo/42")).json()
                if len(bot["commands"]) >= 2:
                    break
                await asyncio.sleep(0.01)
        self.assertIsNone(bot["history"][0]["ended_ms"])
        self.assertEqual(bot["open_positions"][0]["quantity"], "4")
        self.assertIn(f"{closing} at {limit}", bot["unplaced_exit"])
        self.assertIn("limit price", bot["unplaced_exit"])
        self.assertIn("remaining managed quantity", bot["unplaced_exit"])
        self.assertEqual(len(self.intents), 1)
        await self.advance_orders(160, 2)
        self.assertEqual([o["resting"]["action"] for o in self.sent], ["submit", "cancel"])
        self.assertEqual(self.sent[1]["resting"]["target"], "10")
        await self.cancelled()
        (await self.client.post(self.path + "/stop", json=CONFIRMATION)).raise_for_status()
        [bot] = (await self.client.get("/bots/demo/42")).json()
        self.assertNotIn("unplaced_exit", bot)
        self.assertEqual(len(self.intents), 2)

    async def open_entries(
        self,
        group=False,
        oco=False,
        unknown=False,
        replace=False,
        amend=False,
        missed=False,
        merge=False,
        cancel=False,
        revise=False,
        units="0.05",
        blocked=False,
        exit_side=None,
        update=False,
        flat_only=False,
        immediate=False,
        mixed=False,
        simultaneous=False,
        market_first=False,
    ):
        self.config.update(
            strategy_id="resting_test",
            strategy_version=1,
            execution_mode="orders",
            parameters=dict(
                oco=oco,
                simultaneous=simultaneous,
                market_first=market_first,
                group=group,
                replace=replace,
                immediate=immediate,
                amend=amend,
                merge=merge,
                cancel=cancel,
                revise=revise,
            ),
        )
        if exit_side:
            self.config.update(
                strategy_id="reduce_test",
                parameters=dict(
                    side=exit_side,
                    immediate=immediate,
                    mixed=mixed,
                    amend=amend,
                    replace=replace,
                    update=update,
                    flat_only=flat_only,
                ),
            )
        self.config["execution"].update(
            sizing=dict(mode="units", value=units, leverage="1"),
            stop_loss=dict(mode="strategy"),
            take_profit=dict(mode="none"),
        )
        self.intents = []
        self.sent = []
        self.outcomes = {}
        self.facts = asyncio.Queue()
        self.entry_result = dict(status="unknown") if unknown else None
        self.refusal = None
        self.minute = 149
        (
            await self.client.post(self.path + "/start", json=dict(START, demo_orders=True))
        ).raise_for_status()
        await self.advance_orders(150, 0 if blocked else 1)
        if blocked:
            return
        if unknown:
            await self.wait_for_demo(
                lambda: self.outcomes.get(self.sent[0]["command_id"], {}).get("status") == "unknown"
            )
        if missed:
            return
        await self.facts.put(
            [
                dict(
                    kind="order",
                    clientOrderId=self.sent[0]["command_id"],
                    id="10",
                    instrumentId="7",
                    price="101.75",
                    side="BUY",
                    quantity="0.05",
                    time=str(150 * MINUTE),
                )
            ]
        )
        if hasattr(self, "delayed"):
            await self.wait_for_demo(
                lambda: any(
                    call.args[1].get("kind") == "order" for call in self.redis.xadd.await_args_list
                )
            )
            return
        await self.wait_for_demo(
            lambda: self.outcomes[self.sent[0]["command_id"]]["status"] == "accepted"
        )

    async def advance_orders(self, minute, count):
        self.clock.time_ns.return_value = minute * MINUTE * 1_000_000
        for i in range(self.minute + 1, minute + 1):
            await self.events.put([(str(i) + "-0", candle(i))])
        self.minute = minute
        await self.wait_for_demo(lambda: len(self.sent) >= count)


def replacement_strategy(replace, revise, immediate):
    from domain.enums import OrderSide
    from domain.orders import (
        LimitOrder,
        OrderAction,
        OrderCommand,
        OrderProtection,
        StopMarketOrder,
    )

    def instructions(boundary, *_):
        if boundary == 150 * MINUTE:
            original = LimitOrder("buy", OrderSide.BUY, 101.75, 1, replace_group="slot")
            return [OrderCommand(boundary, OrderAction.SUBMIT, "buy", original)]
        if immediate and not revise and boundary == 155 * MINUTE:
            return [
                OrderCommand(
                    boundary,
                    OrderAction.UPDATE,
                    key,
                    LimitOrder(
                        key,
                        OrderSide.BUY,
                        100,
                        1,
                        market=True,
                        only_when_flat=True,
                        protection=OrderProtection(stop_loss_distance=10),
                    ),
                )
                for key in ("inactive", "buy")
            ]
        if boundary == 155 * MINUTE:
            key = "successor" if replace else "buy"
            action = OrderAction.SUBMIT if replace else OrderAction.UPDATE
            order = StopMarketOrder(key, OrderSide.BUY, 105.25, 1, replace_group="slot")
            initial = OrderCommand(boundary, action, key, order)
            if immediate:
                market = LimitOrder(
                    key,
                    OrderSide.BUY,
                    100,
                    1,
                    market=True,
                    protection=OrderProtection(stop_loss_distance=10),
                )
                return [initial, OrderCommand(boundary, OrderAction.UPDATE, key, market)]
            if revise:
                final = "latest" if replace else key
                latest = StopMarketOrder(final, OrderSide.BUY, 106.25, 1, replace_group="slot")
                return [initial, OrderCommand(boundary, action, final, latest)]
            return [
                initial,
                OrderCommand(boundary, OrderAction.CANCEL, key),
                OrderCommand(boundary, OrderAction.UPDATE, key, order),
            ]
        if boundary == 160 * MINUTE:
            other = LimitOrder("other", OrderSide.BUY, 101.75, 1)
            return [OrderCommand(boundary, OrderAction.SUBMIT, "other", other)]
        return []

    return instructions


def mixed_oco_entries(boundary, *_, simultaneous=False, market_first=False):
    from domain.enums import OrderSide
    from domain.orders import LimitOrder, OrderAction, OrderCommand, OrderProtection

    legs = []
    if boundary == 150 * MINUTE:
        legs.append(LimitOrder("buy", OrderSide.BUY, 101.75, 1, oco_group="range"))
    if boundary == (150 if simultaneous else 155) * MINUTE:
        legs.append(
            LimitOrder(
                "sell",
                OrderSide.SELL,
                99,
                1,
                market=True,
                oco_group="range",
                protection=OrderProtection(stop_loss_distance=10),
            )
        )
    if market_first:
        legs.reverse()
    return [OrderCommand(boundary, OrderAction.SUBMIT, leg.order_id, leg) for leg in legs]


def paired_stops(boundary, *_):
    from domain.enums import OrderSide
    from domain.orders import OrderAction, OrderCommand, StopMarketOrder

    if boundary != 150 * MINUTE:
        return []
    return [
        OrderCommand(
            boundary,
            OrderAction.SUBMIT,
            key,
            StopMarketOrder(key, side, level, 1, oco_group="range"),
        )
        for key, side, level in (
            ("buy", OrderSide.BUY, 90250.01),
            ("sell", OrderSide.SELL, 89749.99),
        )
    ]


@register_strategy("resting_test", execution_mode="orders", provides=("stop_loss",))
def resting_strategy(
    *,
    group: bool = False,
    oco: bool = False,
    simultaneous: bool = False,
    market_first: bool = False,
    replace: bool = False,
    immediate: bool = False,
    amend: bool = False,
    merge: bool = False,
    cancel: bool = False,
    revise: bool = False,
):
    from domain.enums import OrderSide
    from domain.orders import (
        LimitOrder,
        OrderAction,
        OrderCommand,
        OrderProtection,
        StopMarketOrder,
    )
    from strategies.base import BarStrategyModel, StrategyDefinition
    from strategies.orders import OrderStrategyModel

    def instructions(boundary, *_):
        def entry(model, price):
            return model(
                "buy", OrderSide.BUY, price, 1, only_when_flat=True, expires_at_ms=180 * MINUTE
            )

        amendments = {
            150: ("buy", False, "slot"),
            155: ("buy", True, "new"),
            160: ("other", False, "slot"),
        }
        merged_group = {
            150: ("buy", False, "original"),
            155: ("other", False, "merged"),
            160: ("buy", True, "merged"),
            165: ("successor", False, "merged"),
        }
        plan = merged_group if merge else amendments
        if (merge or amend) and boundary // MINUTE in plan:
            key, update, replace_group = plan[boundary // MINUTE]
            order = LimitOrder(
                key,
                OrderSide.BUY,
                101.25 if update else 101.75,
                1,
                only_when_flat=amend and update,
                replace_group=replace_group,
            )
            action = OrderAction.UPDATE if update else OrderAction.SUBMIT
            return [OrderCommand(boundary, action, key, order)]
        if replace and boundary in (150 * MINUTE, 155 * MINUTE, 160 * MINUTE):
            key = {150: "buy", 155: "successor", 160: "other"}[boundary // MINUTE]
            order = LimitOrder(
                key,
                OrderSide.BUY,
                101.75,
                1,
                only_when_flat=not immediate,
                market=immediate and key == "successor",
                protection=(
                    OrderProtection(stop_loss_distance=10)
                    if immediate and key == "successor"
                    else None
                ),
                replace_group=None if key == "other" else "slot",
            )
            return [OrderCommand(boundary, OrderAction.SUBMIT, key, order)]
        if group and boundary in (150 * MINUTE, 155 * MINUTE):
            keys = ["buy", "sibling"] if boundary == 150 * MINUTE else ["independent"]
            return [
                OrderCommand(
                    boundary,
                    OrderAction.SUBMIT,
                    key,
                    LimitOrder(key, OrderSide.BUY, 101.75, 1, only_when_flat=True),
                )
                for key in keys
            ]
        if boundary == 150 * MINUTE:
            return [OrderCommand(boundary, OrderAction.SUBMIT, "buy", entry(LimitOrder, 101.75))]
        if boundary == 155 * MINUTE:
            return [OrderCommand(boundary, OrderAction.UPDATE, "buy", entry(LimitOrder, 101.25))]
        if boundary == 160 * MINUTE:
            return [
                OrderCommand(boundary, OrderAction.UPDATE, "buy", entry(StopMarketOrder, 105.25))
            ]
        if boundary == 165 * MINUTE:
            return [
                OrderCommand(boundary, OrderAction.UPDATE, "buy", entry(LimitOrder, 101.25)),
                OrderCommand(
                    boundary,
                    OrderAction.PROTECT,
                    "buy",
                    protection=OrderProtection(stop_price=99.75),
                ),
            ]
        return []

    use_replacement = cancel or revise or (immediate and not replace)
    decide = replacement_strategy(replace, revise, immediate) if use_replacement else instructions
    mixed = partial(mixed_oco_entries, simultaneous=simultaneous, market_first=market_first)
    pair = mixed if immediate else paired_stops
    decide = pair if oco else decide
    model = BarStrategyModel((), ())
    return StrategyDefinition(
        "resting_test",
        (),
        model.build_signals,
        model.build_positions,
        order_model=OrderStrategyModel(
            lambda _, times: [c for t in times for c in decide(t)], decide
        ),
    )


@register_strategy("tier_test", execution_mode="orders", provides=("stop_loss", "take_profit"))
def tier_strategy(*, declared: bool = True):
    from domain.enums import OrderSide
    from domain.orders import LimitOrder, OrderAction, OrderCommand, OrderProtection, TakeProfitTier
    from strategies.base import BarStrategyModel, StrategyDefinition
    from strategies.orders import OrderStrategyModel

    def instructions(boundary, *_):
        if boundary != 150 * MINUTE:
            return []
        entry = LimitOrder("buy", OrderSide.BUY, 101.75, 1)
        protection = OrderProtection(
            stop_price=99.75,
            take_profits=(
                TakeProfitTier(103.25, quantity=0.01),
                TakeProfitTier(104.50, fraction=0.5),
            ),
        )
        return [
            OrderCommand(boundary, OrderAction.SUBMIT, "buy", entry),
            OrderCommand(
                boundary,
                OrderAction.UPDATE,
                "buy",
                LimitOrder("buy", OrderSide.BUY, 101.75, 1, protection=protection),
            ),
        ]

    model = BarStrategyModel((), ())
    return StrategyDefinition(
        "tier_test",
        (),
        model.build_signals,
        model.build_positions,
        metadata={"requires_native_take_profit_tiers": declared},
        order_model=OrderStrategyModel(
            lambda _, times: [c for t in times for c in instructions(t)], instructions
        ),
    )


@register_strategy("reduce_test", execution_mode="orders", provides=("stop_loss",))
def reduce_strategy(
    *,
    side: str = "SELL",
    immediate: bool = False,
    mixed: bool = False,
    amend: bool = False,
    update: bool = False,
    flat_only: bool = False,
    replace: bool = False,
):
    from domain.enums import OrderSide
    from domain.orders import LimitOrder, OrderAction, OrderCommand, OrderProtection
    from strategies.base import BarStrategyModel, StrategyDefinition
    from strategies.orders import OrderStrategyModel

    def instructions(boundary, *_):
        sell = side == "SELL"
        if boundary == 150 * MINUTE:
            entry = LimitOrder(
                "open",
                OrderSide.BUY if sell else OrderSide.SELL,
                100,
                10,
                market=immediate,
                protection=(
                    OrderProtection(stop_loss_distance=10)
                    if immediate
                    else OrderProtection(stop_price=90 if sell else 110)
                ),
            )
            commands = [OrderCommand(boundary, OrderAction.SUBMIT, "open", entry)]
            if mixed:
                extra = LimitOrder(
                    "extra", OrderSide.BUY, 99, 10, protection=OrderProtection(stop_price=90)
                )
                commands.append(OrderCommand(boundary, OrderAction.SUBMIT, "extra", extra))
            return commands
        if amend and boundary == 155 * MINUTE:
            return [
                OrderCommand(
                    boundary, OrderAction.PROTECT, "open", protection=OrderProtection(stop_price=95)
                )
            ]
        if amend and boundary in (160 * MINUTE, 165 * MINUTE):
            key = f"next-{boundary}"
            order = LimitOrder(key, OrderSide.BUY, 99, 1, protection=OrderProtection(stop_price=90))
            return [OrderCommand(boundary, OrderAction.SUBMIT, key, order)]
        if replace and boundary == 165 * MINUTE:
            return [OrderCommand(boundary, OrderAction.CANCEL, "pending")]
        if replace and boundary == 155 * MINUTE:
            pending = LimitOrder(
                "pending",
                OrderSide.BUY,
                99,
                1,
                replace_group="slot",
                protection=OrderProtection(stop_price=90),
            )
            return [OrderCommand(boundary, OrderAction.SUBMIT, "pending", pending)]
        if boundary == (160 if replace else 155) * MINUTE:
            key = "pending" if update else "exit"
            exit_order = LimitOrder(
                key,
                OrderSide[side],
                105 if sell else 95,
                0.02 if immediate else 10,
                market=immediate,
                reduce_only=True,
                only_when_flat=flat_only,
                replace_group="slot" if replace else None,
            )
            action = OrderAction.UPDATE if update else OrderAction.SUBMIT
            return [OrderCommand(boundary, action, key, exit_order)]
        if boundary == 160 * MINUTE:
            return [OrderCommand(boundary, OrderAction.CANCEL, "open")]
        return []

    model = BarStrategyModel((), ())
    return StrategyDefinition(
        "reduce_test",
        (),
        model.build_signals,
        model.build_positions,
        order_model=OrderStrategyModel(
            lambda _, times: [c for t in times for c in instructions(t)], instructions
        ),
    )
