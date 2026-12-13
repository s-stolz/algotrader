"""Run with the broker Python environment against a disposable local Redis."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from itertools import chain
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv("RUN_ACCOUNT_REDIS_TESTS") == "1", "Opt in to account Redis")
class AccountDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_external_fill_during_join_then_missed_change(self):
        server = shutil.which("redis-server")
        if not server:
            self.skipTest("redis-server required")
        with tempfile.TemporaryDirectory(dir="/tmp") as temp:
            path = str(Path(temp) / "account.sock")
            process = subprocess.Popen(
                [server, "--port", "0", "--unixsocket", path, "--save", "", "--appendonly", "no"],
                stdout=subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(30):
                    while not Path(path).exists():
                        await asyncio.sleep(0.01)
                    await self.exercise(path)
            finally:
                process.terminate()
                process.wait(timeout=5)

    async def exercise(self, path):
        modules = ["broker-service", "live-trading-service/src", "realtime-service/app"]
        with patch.object(sys, "path", [str(ROOT / d) for d in modules] + sys.path):
            import httpx
            from app.domain.models import Tick
            from app.infrastructure.account_events import AccountPublisher
            from app.infrastructure.ctrader_symbol_cache import SymbolCache
            from ctrader_open_api.messages import OpenApiMessages_pb2 as api
            from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
            from live_trading.accounts.workspace import Supervisor
            from live_trading.main import create_app
            from redis.asyncio import Redis
            from redis.connection import Connection
            from workspace_events import WorkspaceBridge

        def connect(db):
            return Redis(unix_socket_path=path, decode_responses=True, protocol=2, db=db)

        broker = connect(1)
        publisher = AccountPublisher(broker, "demo", 42, 17)
        live = AccountPublisher(broker, "live", 23, 17)
        supervisor = Supervisor(connect(1), connect(0), limit=17)
        bridge = WorkspaceBridge(connect(0), "demo", "42")
        deal = api.ProtoOAExecutionEvent(ctidTraderAccountId=42)
        deal.deal.CopyFrom(
            type(deal.deal)(
                dealId=4,
                orderId=5,
                positionId=6,
                symbolId=7,
                tradeSide=1,
                filledVolume=123,
                executionPrice=101.2,
                executionTimestamp=1750000000000,
            )
        )
        state = dict(
            accountId="42",
            environment="demo",
            broker="Example",
            mode="NETTED",
            permission="Monitoring only",
            symbols={"7": "BTCUSD"},
            time=1749999999000,
            historyFrom=1749395199000,
            balance="42",
            balanceVersion=1,
            equity="42",
            currency="USD",
            unrealized="0",
            usedMargin="0",
            freeMargin="42",
            positions=[],
            orders=[],
            deals=[],
            moreDeals=False,
        )

        readable = asyncio.Event()
        readable.set()

        unresolved = []

        async def snapshot(request):
            if request.url.path == "/manual-actions":
                self.assertEqual(request.url.params["environment"], "demo")
                self.assertEqual(request.url.params["accountId"], "42")
                return httpx.Response(200, json=unresolved)
            await readable.wait()
            cursor = await publisher.checkpoint()
            if not state["deals"]:
                publisher.receive(deal, SymbolCache())
                await publisher.checkpoint()
            start = int(request.url.params.get("history_from", state["historyFrom"]))
            return httpx.Response(
                200, json=dict(state, cursor=cursor, session=publisher.session, historyFrom=start)
            )

        app = create_app("http://broker", httpx.MockTransport(snapshot), supervisor, "http://db")
        messages = asyncio.Queue()

        class Socket:
            async def send(self, payload):
                messages.put_nowait(json.loads(payload))

        socket = Socket()

        async def receive(kind):
            while True:
                message = await messages.get()
                if message["kind"] == kind:
                    return message

        async def exercise_quotes(row):
            now = time.time_ns() // 1_000_000
            state.update(
                time=now,
                currency="EUR",
                equity="69",
                unrealized="16",
                usedMargin="4",
                freeMargin="65",
                positions=[
                    dict(row, id="20", price="100", quantity="2", time=now, symbol="BTCUSD")
                ],
                valuation=dict(digits=2, costs="-2", routes={}),
            )
            view = (await client.get("/account?refresh=true")).json()
            self.assertTrue(view["stale"])
            state["valuation"]["routes"] = {"7": ["-9"]}
            view = (await client.get("/account")).json()
            bridge.subscribe(socket, dict(view, subscription="valuation"))
            await publisher.quote(9, Tick(1.20, 1.25, now))
            spot = publisher.handler(7)
            await spot(Tick(110, 111, now))
            await self.expect_value(supervisor, "equity", "67.00")
            estimate = await receive("valuation")
            self.assertEqual(estimate["equity"], "67.00")
            self.assertEqual(estimate["freeMargin"], "63.00")
            self.assertEqual(estimate["unrealized"], "14.00")
            self.assertEqual(estimate["stale"], "0")
            await self.check_freshness(now, spot, publisher, supervisor, client, Tick)
            await self.burst(now + 2, publisher, supervisor, bridge.key, Tick, receive)
            bridge.unsubscribe(socket)
            state.update(
                time=now + 500,
                balance="60.00",
                balanceVersion=5,
                usedMargin="2.00",
                positionUpdates={"20": now + 300},
            )
            state["positions"][0]["quantity"] = "1.00"
            state["valuation"].update(costs="-1", margins={"20": "2.00"}, marginMode="SUM")
            publisher.enqueue(dict(kind="balance", balance="60.00", version="5"))
            publisher.enqueue(
                dict(
                    row, kind="position", id="20", time=str(now + 300), quantity="1.00", price="100"
                )
            )
            await publisher.checkpoint()
            await self.expect_value(supervisor, "equity", "50.67")
            margin = api.ProtoOAMarginChangedEvent(
                ctidTraderAccountId=42, positionId=20, usedMargin=345, moneyDigits=2
            )
            publisher.receive(margin, SymbolCache())
            await publisher.checkpoint()
            await self.expect_value(supervisor, "freeMargin", "47.22")
            self.assertEqual(
                (await broker.xrevrange(publisher.key, count=2))[1][1],
                dict(kind="margin", id="20", usedMargin="3.45"),
            )
            await self.check_margin_recovery(
                now, publisher, supervisor, client, margin, SymbolCache(), Tick
            )
            # A recovered session must not reuse retained pre-disconnect quotes.
            state.update(balance="70", balanceVersion=6, time=now + 600)
            state["valuation"]["quoteFrom"] = now + 600
            await client.get("/account")
            await publisher.quote(7, Tick(89, 90, now + 601))
            await asyncio.sleep(0.05)
            self.assertTrue(supervisor.valuation("demo", "42")["stale"])
            await publisher.quote(9, Tick(1.25, 1.30, now + 602))
            await self.expect_value(supervisor, "equity", "60.20")

            state["valuation"]["routes"] = {"7": ["9"]}
            await client.get("/account")
            await self.expect_value(supervisor, "equity", "54.70")
            state["valuation"]["routes"] = {"7": ["-9"]}
            await client.get("/account")
            await self.expect_value(supervisor, "equity", "60.20")

            charge = api.ProtoOAExecutionEvent(ctidTraderAccountId=42, executionType=model.SWAP)
            position = charge.position
            position.positionId = 20
            position.positionStatus = 1
            position.price = 100
            position.utcLastUpdateTimestamp = now + 300
            position.tradeData.symbolId = 7
            position.tradeData.tradeSide = 1
            position.tradeData.volume = 100
            position.moneyDigits = 2
            position.swap = -1000
            readable.clear()
            before_swap = await publisher.checkpoint()
            publisher.receive(charge, SymbolCache())
            after_swap = await publisher.checkpoint()
            events = await broker.xrange(publisher.key, min=f"({before_swap}", max=f"({after_swap}")
            self.assertEqual(
                [entry for _, entry in events if entry["kind"] == "costs"],
                [{"kind": "costs"}],
            )
            await self.expect_stale(supervisor, "60.20")
            state["valuation"]["costs"] = "-11"
            readable.set()
            await self.expect_value(supervisor, "equity", "50.20")
            charge.executionType = model.ORDER_REPLACED
            position.ClearField("swap")
            position.commission = -200
            state["valuation"]["costs"] = "-13"
            publisher.receive(charge, SymbolCache())
            await publisher.checkpoint()
            await self.expect_value(supervisor, "equity", "48.20")

            fee.deal.commission = -115
            state["valuation"]["costs"] = "-14"
            publisher.receive(fee, SymbolCache())
            await publisher.checkpoint()
            await self.expect_value(supervisor, "equity", "47.20")
            self.assertEqual(len((await client.get("/account")).json()["deals"]), 2)

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://live"
            ) as client:
                joined = (await client.get("/account")).json()
                self.assertEqual([d["symbol"] for d in joined["deals"]], ["BTCUSD"])
                state["deals"] = joined["deals"]
                bridge.subscribe(socket, dict(joined, subscription="first"))
                publisher.receive(deal, SymbolCache())
                deal.deal.dealId = 8
                deal.deal.commission = -15
                fee = api.ProtoOAExecutionEvent(
                    ctidTraderAccountId=42, executionType=model.ORDER_FILLED, deal=deal.deal
                )
                detail = deal.deal.closePositionDetail
                detail.grossProfit = 456
                detail.swap = -12
                detail.balance = 4300
                detail.balanceVersion = 2
                deal.order.orderId = 5
                deal.order.positionId = 6
                deal.order.orderType = model.STOP_LOSS_TAKE_PROFIT
                deal.order.clientOrderId = "command-42"
                deal.order.orderStatus = 1
                deal.order.utcLastUpdateTimestamp = 1750000000000
                deal.order.tradeData.symbolId = 7
                deal.order.tradeData.tradeSide = 1
                deal.order.tradeData.volume = 246
                deal.order.executedVolume = 123
                deal.order.limitPrice = 101.2
                deal.position.tradeData.CopyFrom(deal.order.tradeData)
                deal.position.positionId = 6
                deal.position.positionStatus = 1
                deal.position.price = 101.2
                deal.position.stopLoss = 99.68
                deal.position.takeProfit = 104.24
                deal.position.utcLastUpdateTimestamp = 1750000000000
                publisher.receive(deal, SymbolCache())
                fill = await receive("deal")
                self.assertEqual((fill["id"], fill["previous"]), ("8", joined["cursor"]))
                deal.ClearField("deal")
                deal.order.orderStatus = 2
                deal.position.positionStatus = 2
                publisher.receive(deal, SymbolCache())
                await receive("removePosition")
                row = dict(
                    instrumentId="7",
                    side="BUY",
                    quantity="1.23",
                    price="101.2",
                    time="1750000000000",
                )
                broker_rows = [entry for _, entry in await broker.xrange(publisher.key)]
                self.assertEqual(
                    broker_rows[-6:],
                    [
                        dict(
                            row,
                            kind="deal",
                            id="8",
                            orderId="5",
                            positionId="6",
                            clientOrderId="command-42",
                            protectionExit="1",
                            commission="-0.15",
                            grossProfit="4.56",
                            swap="-0.12",
                        ),
                        dict(kind="balance", balance="43.00", version="2"),
                        dict(row, kind="order", id="5", clientOrderId="command-42"),
                        dict(
                            row,
                            kind="position",
                            id="6",
                            quantity="2.46",
                            stopLoss="99.68",
                            takeProfit="104.24",
                        ),
                        dict(
                            kind="removeOrder",
                            id="5",
                            time="1750000000000",
                            status="filled",
                            executedQuantity="1.23",
                            clientOrderId="command-42",
                        ),
                        dict(kind="removePosition", id="6", time="1750000000000"),
                    ],
                )
                changes = [entry for _, entry in await supervisor.workspace.xrange(bridge.key)]
                self.assertEqual(
                    changes,
                    [
                        dict(kind="reset"),
                        dict(row, kind="deal", id="8", symbol="BTCUSD"),
                        dict(kind="balance", balance="43.00"),
                        dict(row, kind="order", id="5", symbol="BTCUSD"),
                        dict(
                            row,
                            kind="position",
                            id="6",
                            symbol="BTCUSD",
                            quantity="2.46",
                            stopLoss="99.68",
                            takeProfit="104.24",
                        ),
                        dict(kind="removeOrder", id="5"),
                        dict(kind="removePosition", id="6"),
                    ],
                )
                deal.ClearField("position")
                deal.order.ClearField("clientOrderId")
                self.assertEqual(
                    supervisor.runtimes["demo:42"].current_view()["deals"][0]["protectionExit"], "1"
                )
                samples = [(broker_rows[-6], 500), (broker_rows[-4], 350), (broker_rows[-2], 300)]
                for order_id, status, volume, expected in (
                    (15, model.ORDER_STATUS_EXPIRED, 0, dict(status="expired")),
                    (
                        16,
                        model.ORDER_STATUS_EXPIRED,
                        123,
                        dict(status="expired", executedQuantity="1.23"),
                    ),
                    (
                        18,
                        model.ORDER_STATUS_FILLED,
                        246,
                        dict(status="filled", executedQuantity="2.46"),
                    ),
                    (86, model.ORDER_STATUS_REJECTED, 0, dict(status="rejected")),
                    (87, model.ORDER_STATUS_CANCELLED, 0, dict(status="cancelled")),
                    (
                        88,
                        model.ORDER_STATUS_CANCELLED,
                        123,
                        dict(status="cancelled", executedQuantity="1.23"),
                    ),
                ):
                    deal.order.orderId = order_id
                    deal.order.orderStatus = status
                    deal.order.executedVolume = volume
                    publisher.receive(deal, SymbolCache())
                    self.assertEqual((await receive("removeOrder"))["id"], str(order_id))
                    fact = (await broker.xrevrange(publisher.key, count=1))[0][1]
                    self.assertEqual(
                        fact,
                        dict(
                            kind="removeOrder", id=str(order_id), time="1750000000000", **expected
                        ),
                    )
                    change = (await supervisor.workspace.xrevrange(bridge.key, count=1))[0][1]
                    self.assertEqual(change, dict(kind="removeOrder", id=str(order_id)))
                    samples.append((fact, 280 if volume else 230))
                for fields, budget in samples:
                    packed = Connection().pack_command(
                        "XADD",
                        publisher.key,
                        "MAXLEN",
                        "~",
                        "17",
                        "*",
                        *chain.from_iterable(fields.items()),
                    )
                    self.assertLessEqual(sum(map(len, packed)), budget)
                intervention = dict(
                    commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
                    environment="demo",
                    accountId="42",
                    targetId="5",
                    action="cancel",
                    status="rejected",
                    reason="Order already filled",
                )
                await supervisor.report_action(intervention)
                update = await receive("action")
                self.assertEqual(update["reason"], "Order already filled")
                entry = (await supervisor.workspace.xrevrange(bridge.key, count=1))[0][1]
                self.assertEqual(
                    entry,
                    dict(
                        kind="action",
                        commandId=intervention["commandId"],
                        targetId="5",
                        action="cancel",
                        status="rejected",
                        reason="Order already filled",
                    ),
                )
                encoded = Connection().pack_command(
                    "XADD",
                    bridge.key,
                    "MAXLEN",
                    "~",
                    "17",
                    "*",
                    *chain.from_iterable(entry.items()),
                )
                self.assertLessEqual(sum(map(len, encoded)), 320)
                unresolved.append(dict(intervention, targetId="55", status="unknown", reason=None))
                state["deals"].append(dict(joined["deals"][0], id="8"))
                await bridge.redis.connection_pool.disconnect()
                await supervisor.workspace.xtrim(bridge.key, maxlen=0, approximate=False)
                state.update(
                    balance="53", balanceVersion=3, time=1750700000000, historyFrom=1750095200000
                )
                state["orders"] = [dict(row, id="17", symbol="BTCUSD", time=1750700000000)]
                await receive("gap")
                restored = (await client.get("/account?refresh=true")).json()
                self.assertEqual(restored["orders"], state["orders"])
                self.assertEqual(restored["actions"], unresolved)
                self.assertEqual(restored["balance"], "53")
                self.assertEqual(len(restored["deals"]), 2)
                bridge.subscribe(socket, dict(restored, subscription="second"))
                self.assertEqual((await receive("ready"))["subscription"], "second")
                await self.check_retention(supervisor, bridge.key, intervention, receive)
                for _ in range(250):
                    publisher.enqueue({"kind": "checkpoint"})
                await publisher.checkpoint()
                self.assertLess(await broker.xlen(publisher.key), 250)
                await exercise_quotes(row)
                await self.check_independent_accounts(live, publisher, supervisor, Tick)
        finally:
            await bridge.close()
            await supervisor.close()
            await live.close()
            await publisher.close()
            await broker.aclose()

    async def check_freshness(self, now, spot, publisher, supervisor, client, tick):
        await spot(tick(112, 113, now + 3_600_000))
        await self.expect_stale(supervisor, "67.00")
        await spot(tick(111, 112, now + 1))
        await self.expect_value(supervisor, "equity", "68.60")
        await spot(tick(109, 0, now + 3_600_000))
        await self.expect_stale(supervisor, "68.60")
        await spot(tick(110, 0, now + 2))
        await self.expect_value(supervisor, "equity", "67.00")
        await publisher.quote(9, tick(1.30, 1.35, now + 3_600_000))
        await self.expect_stale(supervisor, "67.00")
        await publisher.quote(9, tick(1.20, 1.25, now + 3))
        await self.expect_value(supervisor, "equity", "67.00")
        for clock in (now + 60_003, now - 6000):
            with patch("live_trading.accounts.valuation.now_ms", return_value=clock):
                self.assertTrue(supervisor.valuation("demo", "42")["stale"])
                self.assertTrue(supervisor.runtimes["demo:42"].current_view()["stale"])
                self.assertTrue((await client.get("/account")).json()["stale"])

    async def check_margin_recovery(
        self, now, publisher, supervisor, client, margin, symbols, tick
    ):
        retained = supervisor.valuation("demo", "42")
        await publisher.quote(7, tick(92, 91, now + 400))
        await self.expect_stale(supervisor, "50.67")
        margin.usedMargin = 425
        publisher.receive(margin, symbols)
        publisher.enqueue(dict(kind="balance", balance="70", version="6"))
        async with asyncio.timeout(2):
            while (await client.get("/account")).json()["balance"] != "70":
                await asyncio.sleep(0.005)
        self.assertEqual(supervisor.valuation("demo", "42"), dict(retained, stale=True))
        await publisher.quote(7, tick(90, 91, now + 401))
        await self.expect_value(supervisor, "equity", "60.67")
        await self.expect_value(supervisor, "freeMargin", "56.42")

    async def burst(self, now, publisher, supervisor, workspace_key, tick, receive):
        from redis.connection import Connection

        broker = publisher.redis
        quote_key = "account-quotes:v1:demo:42:7"
        start = (await supervisor.workspace.xrevrange(workspace_key, count=1))[0][0]
        halfway = asyncio.Event()

        async def send_quotes():
            for i in range(250):
                await publisher.quote(7, tick(111 + i, 112 + i, now + i + 1))
                if i == 124:
                    halfway.set()
                await asyncio.sleep(0.006)

        async with asyncio.TaskGroup() as tasks:
            producer = tasks.create_task(send_quotes())
            await halfway.wait()
            publisher.enqueue(dict(kind="balance", balance="54.00", version="4"))
            async with asyncio.timeout(0.5):
                self.assertEqual((await receive("balance"))["balance"], "54.00")
            async with asyncio.timeout(0.5):
                while float((current := supervisor.valuation("demo", "42"))["equity"]) < 268:
                    await asyncio.sleep(0.005)
            self.assertFalse(current["stale"])
            self.assertFalse(producer.done())
        await self.expect_value(supervisor, "equity", "468.00")
        async with asyncio.timeout(1):
            while (display := await receive("valuation"))["equity"] != "468.00":
                continue
        self.assertEqual(display["stale"], "0")
        self.assertEqual(display["freeMargin"], "464.00")
        self.assertLess(await broker.xlen(quote_key), 250)
        fields = (await broker.xrevrange(quote_key, count=1))[0][1]
        self.assertEqual(fields, dict(b="360", a="361", t=str(now + 250)))
        updates = [
            (int(cursor.split("-")[0]), entry)
            for cursor, entry in await supervisor.workspace.xrange(workspace_key, min=f"({start}")
            if entry["kind"] == "valuation"
        ]
        self.assertGreaterEqual(len(updates), 5)
        self.assertEqual(updates[-1][1]["equity"], "468.00")
        for earlier, later in zip(updates, updates[4:]):
            self.assertGreaterEqual(later[0] - earlier[0], 1000)
        values = [entry for _, entry in updates]
        self.assertEqual(
            set(values[-1]),
            {"kind", "equity", "unrealized", "freeMargin", "usedMargin", "time", "stale"},
        )
        for key, entry, budget in [(quote_key, fields, 180), (workspace_key, values[-1], 300)]:
            encoded = Connection().pack_command(
                "XADD", key, "MAXLEN", "~", "17", "*", *chain.from_iterable(entry.items())
            )
            self.assertLessEqual(sum(map(len, encoded)), budget)
        await publisher.quote(7, tick(120, 119, now + 251))
        while not supervisor.valuation("demo", "42")["stale"]:
            await asyncio.sleep(0.001)
        self.assertEqual(supervisor.valuation("demo", "42")["equity"], "468.00")
        await publisher.quote(7, tick(90, 91, now + 252))
        while supervisor.valuation("demo", "42")["stale"]:
            await asyncio.sleep(0.001)
        self.assertEqual(supervisor.valuation("demo", "42")["equity"], "35.33")

    async def expect_stale(self, supervisor, equity):
        async with asyncio.timeout(2):
            while not (estimate := supervisor.valuation("demo", "42"))["stale"]:
                await asyncio.sleep(0.005)
            self.assertEqual(estimate["equity"], equity)

    async def expect_value(self, supervisor, field, value):
        async with asyncio.timeout(2):
            while True:
                estimate = supervisor.valuation("demo", "42")
                if not estimate["stale"] and estimate[field] == value:
                    return
                await asyncio.sleep(0.005)

    async def check_retention(self, supervisor, key, intervention, receive):
        for i in range(130):
            await supervisor.report_action(dict(intervention, targetId=str(100 + i)))
            await receive("action")
        self.assertLess(await supervisor.workspace.xlen(key), 130)

    async def check_independent_accounts(self, live, demo, supervisor, tick):
        now = time.time_ns() // 1_000_000
        position = dict(
            id="20",
            instrumentId="7",
            symbol="BTCUSD",
            side="BUY",
            price="100",
            quantity="2",
            time=now,
        )
        snapshot = dict(
            cursor=await live.checkpoint(),
            session=live.session,
            environment="live",
            accountId="23",
            symbols={"7": "BTCUSD", "8": "ETHUSD"},
            time=now,
            positions=[
                position,
                dict(position, id="21", instrumentId="8", symbol="ETHUSD", side="SELL"),
            ],
            orders=[],
            deals=[],
            balance="1000",
            currency="USD",
            equity="1000",
            unrealized="0",
            usedMargin="10",
            freeMargin="990",
            valuation=dict(
                routes={"7": [], "8": []},
                digits=2,
                costs="-1",
                marginMode="SUM",
                margins={"20": "4", "21": "6"},
            ),
        )
        await supervisor.join(snapshot)
        await live.quote(7, tick(110, 111, now))
        await live.quote(8, tick(94, 95, now))
        live.enqueue(dict(kind="margin", id="20", usedMargin="5"))
        await live.checkpoint()
        async with asyncio.timeout(2):
            while supervisor.valuation("live", "23")["freeMargin"] != "1018.00":
                await asyncio.sleep(0.005)
        await demo.quote(7, tick(98, 97, now + 1))
        await self.expect_stale(supervisor, "47.20")
        live.enqueue(dict(kind="balance", balance="1100", version="8"))
        await live.checkpoint()
        async with asyncio.timeout(2):
            while supervisor.valuation("live", "23")["equity"] != "1129.00":
                await asyncio.sleep(0.005)
        self.assertFalse(supervisor.valuation("live", "23")["stale"])
        await demo.quote(7, tick(89, 90, now + 2))
        await self.expect_value(supervisor, "equity", "47.20")
        self.assertEqual(supervisor.valuation("live", "23")["freeMargin"], "1118.00")
