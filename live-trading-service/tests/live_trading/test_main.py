import unittest

import httpx
from live_trading.main import create_app


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_snapshot_and_broker_failures_are_distinct(self):
        state = {
            "accountId": "9007199254740993",
            "permission": "Monitoring only",
            "environment": "demo",
            "mode": "NETTED",
            "currency": "USD",
            "broker": "Example",
            "balance": "42.00",
            "equity": "42.00",
            "unrealized": "0.00",
            "usedMargin": "0",
            "freeMargin": "42.00",
            "positions": [],
            "orders": [],
            "deals": [],
            "time": 1750000000123,
            "moreDeals": False,
        }
        status = 200

        def broker(request):
            self.assertEqual(str(request.url), "http://broker/accounts/configured")
            return httpx.Response(status, json=state)

        app = create_app("http://broker", httpx.MockTransport(broker))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            response = await client.get("/account")
            self.assertEqual(response.json(), state)
            self.assertEqual(response.headers["cache-control"], "no-store")
            for status in (403, 503):
                self.assertEqual((await client.get("/account")).status_code, status)

    async def test_switch_and_recovery_keep_the_selected_broker_route(self):
        from unittest.mock import AsyncMock, Mock

        paths = []
        state = dict(
            accountId="42",
            environment="live",
            mode="HEDGED",
            broker="B",
            permission="Trading",
            balance="0",
            equity="0",
            unrealized="0",
            currency="USD",
            usedMargin=None,
            freeMargin=None,
            positions=[],
            orders=[],
            deals=[],
            moreDeals=False,
            time=10,
            cursor="1-0",
            session="s",
            balanceVersion=0,
            symbols={},
        )

        def broker(request):
            paths.append(str(request.url))
            return httpx.Response(
                200, json=dict(state, historyFrom=int(request.url.params.get("history_from", 5)))
            )

        supervisor = Mock(history_boundary=Mock(return_value=1), join=AsyncMock(return_value=state))
        app = create_app("http://broker", httpx.MockTransport(broker), supervisor)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            response = await client.get("/account?account_id=42&environment=live")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                paths,
                ["http://broker/accounts/live/42", "http://broker/accounts/live/42?history_from=1"],
            )
            self.assertEqual(
                (await client.get("/account?account_id=42&environment=demo")).status_code, 503
            )
            self.assertEqual((await client.get("/account?account_id=42")).status_code, 422)


class ManualActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_ack_duplicate_and_permission_loss(self):
        import asyncio
        import json
        import time
        from unittest.mock import AsyncMock
        from uuid import uuid4

        from live_trading.accounts.workspace import Supervisor

        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xrange.return_value = [("1-0", {"kind": "checkpoint"})]
        redis.xadd.return_value = "2-0"

        async def idle(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = idle
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="1-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={"7": "BTCUSD"},
            time=time.time_ns() // 1000000,
            permission="Trading",
            positions=[dict(id="6", instrumentId="7", side="BUY", quantity="2.50")],
            orders=[],
            deals=[],
        )
        await supervisor.join(snapshot)
        data = dict(
            environment="demo",
            accountId="42",
            instrumentId="7",
            targetId="6",
            action="close",
            side="BUY",
            remaining="2.50",
            quantity="1.25",
            commandId=str(uuid4()),
        )
        records = {}
        sent = []
        arrived = asyncio.Event()
        release = asyncio.Event()
        verified = False

        async def handle(request):
            body = json.loads(request.content or "{}")
            path = request.url.path
            if path == "/manual-actions":
                key = body["commandId"]
                if key in records:
                    return httpx.Response(200, json=records[key])
                records[key] = dict(body, status="pending")
                return httpx.Response(201, json=records[key])
            if path.startswith("/manual-actions/"):
                record = records[path.split("/")[-1]]
                record.update(body)
                return httpx.Response(200, json=record)
            if path == "/accounts/actions":
                self.assertEqual(request.headers["X-Account-Id"], "42")
                self.assertEqual(records[body["commandId"]]["status"], "pending")
                sent.append(body)
                arrived.set()
                await release.wait()
                return httpx.Response(200, json=dict(status="pending", orderId="5"))
            self.assertEqual(path, "/accounts/actions/readback")
            self.assertEqual(body["orderId"], "5")
            return httpx.Response(200, json=dict(status="confirmed" if verified else "unknown"))

        app = create_app("http://broker", httpx.MockTransport(handle), supervisor, "http://db")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            task = asyncio.create_task(client.post("/actions", json=data))
            await asyncio.wait_for(arrived.wait(), 1)
            retry = await client.post("/actions", json=data)
            self.assertEqual(retry.json()["status"], "pending")
            release.set()
            result = await task
            self.assertEqual(result.json()["status"], "unknown")
            verified = True
            check = await client.get("/actions/" + data["commandId"])
            self.assertEqual(check.json()["status"], "confirmed")
            await supervisor.join(dict(snapshot, permission="Monitoring only"), refresh=True)
            result = await client.post("/actions", json=dict(data, commandId=str(uuid4())))
            self.assertEqual(result.json()["status"], "rejected")
            self.assertEqual(sent, [data])

            await supervisor.join(snapshot, refresh=True)
            redis.xadd.side_effect = idle
            for _ in range(64):
                await supervisor.report_action(dict(data, status="confirmed"))
            with self.assertLogs("live_trading.accounts.workspace", level="WARNING"):
                result = await client.post("/actions", json=dict(data, commandId=str(uuid4())))
            self.assertEqual(sent, [data])
            self.assertEqual(result.json()["status"], "rejected")
            self.assertIn("reconnect", result.json()["reason"])
