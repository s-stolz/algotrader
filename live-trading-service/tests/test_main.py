import unittest

import httpx
from main import create_app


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
