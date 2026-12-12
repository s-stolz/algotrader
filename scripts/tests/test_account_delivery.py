"""Run with the broker Python environment against a disposable local Redis."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
                async with asyncio.timeout(10):
                    while not Path(path).exists():
                        await asyncio.sleep(0.01)
                    await self.exercise(path)
            finally:
                process.terminate()
                process.wait(timeout=5)

    async def exercise(self, path):
        modules = ["broker-service", "live-trading-service", "realtime-service/app"]
        with patch.object(sys, "path", [str(ROOT / d) for d in modules] + sys.path):
            import httpx
            from app.infrastructure.account_events import AccountPublisher
            from app.infrastructure.ctrader_symbol_cache import SymbolCache
            from ctrader_open_api.messages import OpenApiMessages_pb2 as api
            from main import create_app
            from redis.asyncio import Redis
            from redis.connection import Connection
            from workspace import Supervisor
            from workspace_events import WorkspaceBridge

        def connect(db):
            return Redis(unix_socket_path=path, decode_responses=True, protocol=2, db=db)

        broker = connect(1)
        publisher = AccountPublisher(broker, "demo", 42, 17)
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
            mode="HEDGED",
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

        unresolved = []

        async def snapshot(request):
            if request.url.path == "/manual-actions":
                self.assertEqual(request.url.params["environment"], "demo")
                self.assertEqual(request.url.params["accountId"], "42")
                return httpx.Response(200, json=unresolved)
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
                detail = deal.deal.closePositionDetail
                detail.grossProfit = 456
                detail.swap = -12
                detail.balance = 4300
                detail.balanceVersion = 2
                deal.order.orderId = 5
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
                            commission="-0.15",
                            grossProfit="4.56",
                            swap="-0.12",
                        ),
                        dict(kind="balance", balance="43.00", version="2"),
                        dict(row, kind="order", id="5", clientOrderId="command-42"),
                        dict(row, kind="position", id="6", quantity="2.46"),
                        dict(kind="removeOrder", id="5", time="1750000000000"),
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
                        dict(row, kind="position", id="6", symbol="BTCUSD", quantity="2.46"),
                        dict(kind="removeOrder", id="5"),
                        dict(kind="removePosition", id="6"),
                    ],
                )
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
                await receive("gap")
                restored = (await client.get("/account?refresh=true")).json()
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
        finally:
            await bridge.close()
            await supervisor.close()
            await publisher.close()
            await broker.aclose()

    async def check_retention(self, supervisor, key, intervention, receive):
        for i in range(130):
            await supervisor.report_action(dict(intervention, targetId=str(100 + i)))
            await receive("action")
        self.assertLess(await supervisor.workspace.xlen(key), 130)
