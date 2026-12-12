from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.api.routers import orders
from app.domain.value_objects import AccountId
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .fakes import FakeOrderService


def _request_with_json(payload: dict):
    body = json.dumps(payload).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "query_string": b"",
    }
    return Request(scope, receive)


class OrdersRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_keeps_its_account_while_another_view_opens(self):
        started = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def cancel(account, order):
            started.set()
            await release.wait()
            sent.append((int(account), int(order)))

        def entry(environment, trading):
            return SimpleNamespace(
                environment=environment,
                available=True,
                read=AsyncMock(return_value=SimpleNamespace(can_trade=trading)),
                host=SimpleNamespace(
                    order_service=SimpleNamespace(
                        cancel_order=cancel, get_open_orders=AsyncMock(return_value=[])
                    )
                ),
            )

        app = FastAPI()
        app.include_router(orders.router)
        app.state.container = SimpleNamespace(
            accounts={"42": entry("demo", True), "23": entry("live", False)}
        )
        demo = {"X-Account-Id": "42", "X-Broker-Environment": "demo"}
        live = {"X-Account-Id": "23", "X-Broker-Environment": "live"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            pending = asyncio.create_task(client.delete("/orders/44", headers=demo))
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual((await client.get("/orders/open", headers=live)).status_code, 200)
            self.assertEqual((await client.delete("/orders/44", headers=live)).status_code, 403)
            release.set()
            self.assertEqual((await pending).status_code, 200)
            wrong = demo | {"X-Broker-Environment": "live"}
            self.assertEqual((await client.delete("/orders/44", headers=wrong)).status_code, 403)
        self.assertEqual(sent, [(42, 44)])

    async def test_place_order(self) -> None:
        request = _request_with_json(
            {
                "symbol": "EURUSD",
                "orderType": "MARKET",
                "tradeSide": "BUY",
                "volume": 100,
            }
        )
        response = await orders.place_order(request, AccountId(123), FakeOrderService())
        self.assertEqual(response["status"], "accepted")

    async def test_get_open_orders(self) -> None:
        response = await orders.get_open_orders(AccountId(123), FakeOrderService())
        self.assertEqual(response[0]["order_type"], "MARKET")


if __name__ == "__main__":
    unittest.main()
