from __future__ import annotations

import json
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.api.dependencies import get_container, get_market_data_service
from app.api.routers import accounts, market_data, orders, setup
from app.domain.models import Account
from app.infrastructure.config import ServiceContainer
from app.infrastructure.ctrader_client import CtraderClient
from app.infrastructure.ctrader_oauth_client import CtraderOAuthClient
from app.settings import Settings
from ctrader_open_api.messages import OpenApiMessages_pb2 as messages
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.api.routers.fakes import FakeMarketDataService


class SetupCatalogueTests(unittest.TestCase):
    def setUp(self) -> None:
        app = FastAPI()
        app.include_router(setup.router)
        app.dependency_overrides[get_market_data_service] = FakeMarketDataService
        app.dependency_overrides[get_container] = lambda: SimpleNamespace(
            accounts={
                "1": SimpleNamespace(
                    environment="demo",
                    read=AsyncMock(return_value=Account(account_id=1, broker_name="demo")),
                )
            }
        )
        self.client = TestClient(app)
        self.environment = patch.dict("os.environ", {"ACCOUNT_ID": "1"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_connection_uses_configured_authorized_account(self) -> None:
        response = self.client.get("/connection")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "provider": "ctrader",
                "account_id": "1",
                "environment": "demo",
                "broker_name": "demo",
            },
        )

    def test_verified_instrument_keeps_uncertain_valuation_fields_unresolved(self) -> None:
        response = self.client.get("/setup/instruments/1?account_id=1")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["broker_account_id"], "1")
        self.assertEqual(body["broker_symbol_id"], 1)
        self.assertEqual(body["symbol"], "EURUSD")
        self.assertIsNone(body["min_move"])
        self.assertIsNone(body["contract_multiplier"])
        self.assertEqual(body["suggested_min_move"], 0.00001)

    def test_unenrolled_account_identified_on_both_setup_routes(self) -> None:
        for path in ("/connection", "/setup/instruments/1"):
            response = self.client.get(path, params={"account_id": "4"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], "Broker account is not enrolled.")

    def test_other_account_and_unknown_instrument_rejected(self) -> None:
        self.assertEqual(self.client.get("/setup/instruments/1?account_id=2").status_code, 409)
        self.assertEqual(self.client.get("/setup/instruments/999").status_code, 404)

    def test_unauthorized_configured_account_rejected(self) -> None:
        with patch.dict("os.environ", {"ACCOUNT_ID": "2"}):
            self.assertEqual(self.client.get("/connection").status_code, 503)


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_renewal_is_isolated_and_reconnect_restores_only_that_account(self):
        grants = {i: secrets.token_hex() for i in (1, 2, 3)}
        extra = {
            str(i): dict(
                ACCOUNT_ID=str(i),
                CTRADER_HOST_TYPE="live" if i == 3 else "demo",
                CTRADER_ACCESS_TOKEN=grants[i],
                CTRADER_REFRESH_TOKEN=secrets.token_hex(),
                CTRADER_ACCESS_TOKEN_ISSUED_AT="1",
                CTRADER_ACCESS_TOKEN_EXPIRES_AT="9999999999",
            )
            for i in (2, 3)
        }
        env = dict(
            BROKER_TOKEN_REFRESH_MAX_RETRIES="0",
            BROKER_CTRADER_REQUEST_TIMEOUT_SECONDS="0.1",
            ACCOUNT_ID="1",
            CTRADER_HOST_TYPE="demo",
            CTRADER_ACCESS_TOKEN=grants[1],
            CTRADER_REFRESH_TOKEN=secrets.token_hex(),
            CTRADER_SECRET=secrets.token_hex(),
            CTRADER_CLIENT_ID="id",
            CTRADER_ADDITIONAL_ACCOUNTS=json.dumps(extra),
        )
        redis = Mock(
            hgetall=AsyncMock(return_value={}),
            hset=AsyncMock(),
            ping=AsyncMock(),
            aclose=AsyncMock(),
            close=AsyncMock(),
        )

        with (
            patch("app.infrastructure.config.Redis.from_url", return_value=redis),
            patch.object(CtraderClient, "connect", AsyncMock()),
            patch.object(CtraderClient, "disconnect", AsyncMock()),
            patch.object(CtraderClient, "is_connected", True),
            patch.object(CtraderClient, "_send_request", self.broker(grants)),
            patch.object(
                CtraderOAuthClient, "refresh_access_token", side_effect=RuntimeError(grants[2])
            ),
        ):
            for expired, pending in ((True, ""), (False, "2"), (False, "")):
                unavailable = expired or bool(pending)
                env["BROKER_PENDING_RECONNECTS"] = pending
                extra["2"]["CTRADER_ACCESS_TOKEN_EXPIRES_AT"] = "2" if expired else "9999999999"
                env["CTRADER_ADDITIONAL_ACCOUNTS"] = json.dumps(extra)
                with patch.dict("os.environ", env):
                    container = ServiceContainer(Settings.from_env())
                    app = FastAPI()
                    for router in (
                        setup.router,
                        accounts.router,
                        market_data.router,
                        orders.router,
                    ):
                        app.include_router(router)
                    app.state.container = container
                    client = TestClient(app)
                    with self.assertLogs(level="INFO") as logs:
                        await container.startup()
                    try:
                        result = client.get("/connections")
                        self.assertEqual(result.status_code, 200)
                        self.assertNotIn(grants[2], result.text + str(logs.output))
                        rows = {r["account_id"]: r for r in result.json()}
                        self.assertEqual(set(rows), {"1", "2", "3"})
                        self.assertEqual(rows["2"]["ready"], not unavailable)
                        self.assertEqual(rows["3"]["environment"], "live")
                        self.assertEqual(rows["1"]["mode"], "hedged")
                        self.assertEqual(rows["1"]["can_trade"], True)
                        self.assertEqual(client.get("/connection").json()["account_id"], "1")
                        self.assertEqual(
                            client.get("/connection?account_id=3").json()["environment"], "live"
                        )
                        self.assertEqual(
                            {row["account_id"] for row in client.get("/accounts/").json()},
                            {1, 3} if unavailable else {1, 2, 3},
                        )
                        for i in (1, 2, 3, 1):
                            response = client.get("/symbols/", headers={"X-Account-Id": str(i)})
                            if unavailable and i == 2:
                                self.assertEqual(response.status_code, 503)
                            else:
                                self.assertEqual(response.json()[0]["symbolId"], 100 + i)
                        if not unavailable:
                            self.assertEqual(rows["2"]["mode"], "netted")
                            self.assertFalse(rows["2"]["can_trade"])
                            self.assertEqual(
                                client.delete(
                                    "/orders/123", headers={"X-Account-Id": "2"}
                                ).status_code,
                                403,
                            )
                        self.assertEqual(
                            client.get("/symbols/", headers={"X-Account-Id": "4"}).status_code, 403
                        )
                    finally:
                        await container.shutdown()

    def broker(self, grants):
        async def broker(client, request):
            if isinstance(request, messages.ProtoOAGetAccountListByAccessTokenReq):
                i = next(key for key, value in grants.items() if value == request.accessToken)
                response = messages.ProtoOAGetAccountListByAccessTokenRes(
                    permissionScope=int(i != 2)
                )
                response.ctidTraderAccount.add(ctidTraderAccountId=i, isLive=i == 3)
                return response
            i = request.ctidTraderAccountId
            if isinstance(request, messages.ProtoOAAccountAuthReq):
                self.assertEqual(grants[i], request.accessToken)
                return messages.ProtoOAAccountAuthRes(ctidTraderAccountId=i)
            if isinstance(request, messages.ProtoOATraderReq):
                response = messages.ProtoOATraderRes(ctidTraderAccountId=i)
                response.trader.ctidTraderAccountId = i
                response.trader.brokerName = "Broker"
                response.trader.accountType = int(i == 2)
                response.trader.accessRights = 0
                return response
            if isinstance(request, messages.ProtoOASymbolsListReq):
                response = messages.ProtoOASymbolsListRes(ctidTraderAccountId=i)
                response.symbol.add(symbolId=100 + i, symbolName="BTCUSD")
                return response
            raise AssertionError(type(request).__name__)

        return broker
