"""Run in the live trading environment with an isolated Redis Unix socket."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv("RUN_ACCOUNT_REDIS_TESTS") == "1", "Opt in to account Redis")
class BotDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_and_fill_while_history_is_loading(self):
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
        modules = ["live-trading-service/src", "realtime-service/app"]
        with patch.object(sys, "path", [str(ROOT / d) for d in modules] + sys.path):
            import httpx
            from live_trading.accounts.workspace import Supervisor
            from live_trading.main import create_app
            from redis.asyncio import Redis
            from workspace_events import WorkspaceBridge

        def connect(db):
            return Redis(unix_socket_path=path, decode_responses=True, protocol=2, db=db)

        broker = connect(1)
        supervisor = Supervisor(broker, connect(0), limit=17)
        bridge = WorkspaceBridge(connect(0), "demo", "42")
        self.addAsyncCleanup(supervisor.close)
        self.addAsyncCleanup(bridge.close)
        path = "/bots/demo/42/1"
        confirmation = {"request_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
        account, loading, cancelled, upstream = self.dependencies(httpx, path, confirmation)

        def candle(index):
            return dict(t=str(index * 60000), o=101, h=101, l=101, c=101, v=1)

        key = "account-events:v1:demo:42"
        await broker.set(key + ":session", "broker")
        account["cursor"] = await broker.xadd(key, {"kind": "checkpoint"})
        feed = "candles:42:BTCUSD:M1"
        cursor = await broker.xadd(feed, candle(149))
        await broker.hset(
            "chart-tail:" + feed,
            mapping=dict(
                current=json.dumps(candle(149)),
                previous=json.dumps(candle(148)),
                cursor=cursor,
                instrument="7",
                environment="demo",
                continuity="session",
            ),
        )
        app = create_app(
            "http://broker", httpx.MockTransport(upstream), supervisor, database_url="http://db"
        )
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

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            joined = (
                (await client.get("/account?environment=demo&account_id=42"))
                .raise_for_status()
                .json()
            )
            bridge.subscribe(socket, dict(joined, subscription="first"))
            response = await client.post(path + "/start", json=confirmation)
            run = response.raise_for_status().json()
            self.assertEqual(run["execution_id"], 17)
            await loading.wait()
            change = await receive("bot")
            self.assertEqual(change["previous"], joined["cursor"])
            fields = {"kind": "bot", "id": "1"}
            self.assertEqual((await bridge.redis.xrevrange(bridge.key, count=1))[0][1], fields)
            connection = await bridge.redis.connection_pool.get_connection()
            try:
                encoded = connection.pack_command(
                    "XADD",
                    bridge.key,
                    "MAXLEN",
                    "~",
                    17,
                    "*",
                    "kind",
                    "bot",
                    "id",
                    "9007199254740991",
                )
                self.assertLessEqual(len(b"".join(encoded)), 160)
            finally:
                await bridge.redis.connection_pool.release(connection)
            await broker.xadd(feed, candle(150))
            await broker.xadd(
                key,
                dict(
                    kind="deal",
                    id="4",
                    orderId="5",
                    clientOrderId="41459563-e9c2-42dd-8db4-5c66cd4e385b",
                    positionId="6",
                    instrumentId="7",
                    side="BUY",
                    quantity="1",
                    price="102",
                    time=str(150 * 60_000),
                ),
            )
            self.assertEqual((await receive("deal"))["id"], "4")
            bridge.unsubscribe(socket)
            stop = {"execution_id": run["execution_id"]}
            (await client.post(path + "/stop", json=stop)).raise_for_status()
            await cancelled.wait()
            for i in range(250):
                await broker.xadd(key, dict(kind="balance", balance=str(i), version=str(i + 1)))
            while (await bridge.redis.xrevrange(bridge.key, count=1))[0][1].get("balance") != "249":
                await asyncio.sleep(0.01)
            self.assertLess(await bridge.redis.xlen(bridge.key), 250)
            bridge.subscribe(socket, dict(joined, subscription="stale"))
            await receive("gap")
            bot = (await client.get("/bots/demo/42")).raise_for_status().json()[0]
            self.assertIsNotNone(bot["history"][0]["ended_ms"])

    def dependencies(self, httpx, path, confirmation):
        account = dict(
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
            time=149 * 60000,
            historyFrom=0,
            symbols={"7": "BTCUSD"},
            session="broker",
            balanceVersion=0,
        )
        history = []
        bot = dict(
            id=1,
            instrument_id="7",
            history=history,
            configuration=dict(
                strategy_id="sma_crossover",
                strategy_version=2,
                symbol="BTCUSD",
                timeframe="M5",
                parameters=dict(fast_window=8, slow_window=21),
                execution=dict(allowed_directions="long_only"),
            ),
        )
        market = dict(
            symbol_id=9,
            source_type="broker",
            broker_provider="ctrader",
            broker_account_id="42",
            broker_environment="demo",
            broker_symbol_id=7,
            symbol="BTCUSD",
        )
        responses = {
            "/connection": dict(account_id="42", environment="demo"),
            "/symbols/": [dict(symbolId=7, symbolName="BTCUSD")],
            "/markets": [market],
            "/accounts/demo/42": account,
            "/manual-actions": [],
            "/bots/demo/42": [bot],
        }

        loading = asyncio.Event()
        cancelled = asyncio.Event()

        async def upstream(request):
            if request.url.path == "/candles/BTCUSD":
                loading.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            if request.url.path == path + "/start":
                self.assertEqual(json.loads(request.content), confirmation)
                history.append(
                    dict(**confirmation, execution_id=17, started_ms=149 * 60000, ended_ms=None)
                )
                return httpx.Response(200, json=history[0])
            if request.url.path == path + "/stop":
                self.assertEqual(json.loads(request.content)["execution_id"], 17)
                history[0]["ended_ms"] = 150 * 60000
                return httpx.Response(200, json=history[0])
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, json=responses[request.url.path])

        return account, loading, cancelled, upstream
