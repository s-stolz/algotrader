from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.api.dependencies import get_account_service
from app.api.routers import accounts
from app.application.services.account_service import AccountService
from app.infrastructure.account_events import AccountPublisher
from app.infrastructure.ctrader_client import CtraderClient, Protobuf
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .fakes import FakeAccountService


class AccountsRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_accounts(self) -> None:
        response = await accounts.list_accounts(FakeAccountService())
        self.assertIn("account_id", response[0])


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_snapshot_uses_the_enrolled_grant_and_environment(self):
        with patch.object(CtraderClient, "_create_client"):
            broker = CtraderClient(Mock(account_id="1", host_type="live", access_token="primary"))
        broker.bind_account(1, lambda: "primary")
        broker.bind_account(2, lambda: "selected")
        app = FastAPI()
        app.include_router(accounts.router)
        app.state.container = SimpleNamespace(
            accounts={
                "2": SimpleNamespace(
                    environment="live", host=SimpleNamespace(broker_client=broker), available=True
                )
            }
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with patch.object(
                broker,
                "_send_request",
                AsyncMock(return_value=api.ProtoOAGetAccountListByAccessTokenRes()),
            ) as send:
                self.assertEqual((await client.get("/accounts/demo/2")).status_code, 403)
                self.assertEqual((await client.get("/accounts/live/2")).status_code, 403)
                self.assertEqual(
                    [call.args[0].accessToken for call in send.await_args_list], ["selected"]
                )

    async def test_only_confirmed_access_failures_require_reauthorization(self):
        access = api.ProtoOAGetAccountListByAccessTokenRes()
        access.ctidTraderAccount.add(ctidTraderAccountId=123, isLive=False)
        credentials = Mock(account_id="123", host_type="demo", access_token="test")
        app = FastAPI()
        app.include_router(accounts.router)
        app.dependency_overrides[get_account_service] = lambda: AccountService(broker)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            authorized = api.ProtoOAAccountAuthRes(ctidTraderAccountId=123)
            for stage, previous in (
                ("list", []),
                ("authorize", [access]),
                ("symbols", [access, authorized]),
            ):
                for reply, status in (
                    (api.ProtoOAErrorRes(errorCode="REQUEST_FREQUENCY_EXCEEDED"), 503),
                    (api.ProtoOATraderRes(ctidTraderAccountId=123), 503),
                    (api.ProtoOAErrorRes(errorCode="CH_ACCESS_TOKEN_INVALID"), 403),
                    (api.ProtoOAErrorRes(errorCode="OA_AUTH_TOKEN_EXPIRED"), 403),
                    (api.ProtoOAErrorRes(errorCode="ACCOUNT_NOT_AUTHORIZED"), 403),
                ):
                    with self.subTest(stage=stage, reply=str(reply)):
                        with patch.object(CtraderClient, "_create_client"):
                            broker = CtraderClient(credentials)
                        send = AsyncMock(side_effect=[*previous, reply])
                        with patch.object(broker, "_send_request", send):
                            response = await client.get("/accounts/configured")
                        self.assertEqual(response.status_code, status)

    async def test_configured_monitoring_account_includes_external_exposure(self):
        account = 9007199254740993
        token = api.ProtoOAGetAccountListByAccessTokenRes(permissionScope="SCOPE_VIEW")
        token.ctidTraderAccount.add(ctidTraderAccountId=account, isLive=False)
        trader = api.ProtoOATraderRes(ctidTraderAccountId=account)
        trader.trader.CopyFrom(
            type(trader.trader)(
                ctidTraderAccountId=account,
                brokerName="Example",
                depositAssetId=1,
                accountType="HEDGED",
                accessRights="FULL_ACCESS",
                moneyDigits=3,
                balance=123456,
            )
        )
        assets = api.ProtoOAAssetListRes(ctidTraderAccountId=account)
        assets.asset.add(assetId=1, name="USD")
        symbols = api.ProtoOASymbolsListRes(ctidTraderAccountId=account)
        symbols.symbol.add(symbolId=2, symbolName="BTCEUR", quoteAssetId=3)
        conversion = api.ProtoOASymbolsForConversionRes(ctidTraderAccountId=account)
        conversion.symbol.add(symbolId=9, baseAssetId=1, quoteAssetId=3)
        spots = []
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=account)
        position = book.position.add(
            positionId=account + 2, price=102.123456789, usedMargin=123, moneyDigits=2
        )
        position.tradeData.symbolId = 2
        position.tradeData.volume = 1234
        position.tradeData.tradeSide = 1
        order = book.order.add(orderId=7, limitPrice=100, executedVolume=123)
        position.utcLastUpdateTimestamp = 125
        order.utcLastUpdateTimestamp = 126
        order.tradeData.CopyFrom(position.tradeData)
        pnl = api.ProtoOAGetPositionUnrealizedPnLRes(ctidTraderAccountId=account, moneyDigits=4)
        pnl.positionUnrealizedPnL.add(
            positionId=account + 2, netUnrealizedPnL=-123, grossUnrealizedPnL=-90
        )
        deals = api.ProtoOADealListRes(ctidTraderAccountId=account)
        deals.deal.add(
            dealId=account + 4,
            symbolId=2,
            filledVolume=123,
            executionTimestamp=1750000000123,
            executionPrice=102.123456789,
        )
        replies = dict(
            SymbolsForConversion=conversion,
            GetAccountListByAccessToken=token,
            Trader=trader,
            AssetList=assets,
            AccountAuth=api.ProtoOAAccountAuthRes(ctidTraderAccountId=account),
            SymbolsList=symbols,
            Reconcile=book,
            GetPositionUnrealizedPnL=pnl,
            DealList=deals,
        )

        windows = []
        truncated = False

        async def send(request):
            if isinstance(request, api.ProtoOASubscribeSpotsReq):
                self.assertTrue(request.subscribeToSpotTimestamp)
                spots.extend(request.symbolId)
                return api.ProtoOASubscribeSpotsRes(ctidTraderAccountId=account)
            if isinstance(request, api.ProtoOADealListReq):
                windows.append((request.fromTimestamp, request.toTimestamp))
                page = api.ProtoOADealListRes(ctidTraderAccountId=account)
                page.CopyFrom(deals)
                page.hasMore = truncated or len(windows) == 1
                if len(windows) == 2:
                    page.deal.add(
                        dealId=3, symbolId=2, filledVolume=100, executionTimestamp=1750000000000
                    )
                return page
            return replies[type(request).__name__[7:-3]]

        with patch.object(CtraderClient, "_create_client"):
            broker = CtraderClient(
                Mock(account_id=str(account), host_type="demo", access_token="test")
            )
        redis = AsyncMock()
        redis.xadd.return_value = "1-0"
        broker.publishers[account] = AccountPublisher(redis, "demo", account, 17)
        self.addAsyncCleanup(broker.publishers[account].close)
        app = FastAPI()
        app.include_router(accounts.router)
        app.dependency_overrides[get_account_service] = lambda: AccountService(broker)
        with patch.object(broker, "_send_request", send):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                start = 1749300000000
                with patch(
                    "app.infrastructure.account_snapshot.time.time_ns",
                    return_value=1750000001000000000,
                ):
                    response = await client.get(f"/accounts/configured?history_from={start}")
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data["accountId"], str(account))
                self.assertEqual(data["permission"], "Monitoring only")
                self.assertEqual(data["currency"], "USD")
                self.assertEqual(data["equity"], "123.4437")
                self.assertEqual(data["freeMargin"], "122.2137")
                self.assertEqual(data["positionUpdates"], {str(account + 2): 125})
                self.assertEqual(data["orderUpdates"], {"7": 126})
                self.assertEqual(data["positions"][0]["quantity"], "12.34")
                self.assertEqual(data["positions"][0]["symbol"], "BTCEUR")
                self.assertEqual(
                    data["valuation"],
                    dict(
                        costs="-0.0033",
                        digits=3,
                        routes={"2": ["-9"]},
                        margins={str(account + 2): "1.23"},
                        marginMode="MAX",
                        quoteFrom=broker.publishers[account].quote_from,
                    ),
                )
                self.assertCountEqual(spots, [2, 9])
                await broker._emit_tick(
                    api.ProtoOASpotEvent(
                        ctidTraderAccountId=account,
                        symbolId=9,
                        bid=120000,
                        ask=125000,
                        timestamp=1750000000000,
                    )
                )
                self.assertEqual(
                    redis.xadd.await_args.args,
                    (
                        f"account-quotes:v1:demo:{account}:9",
                        dict(b="1.2", a="1.25", t="1750000000000"),
                    ),
                )
                self.assertEqual(data["orders"][0]["quantity"], "11.11")
                self.assertEqual(data["deals"][0]["id"], str(account + 4))
                self.assertEqual(data["deals"][0]["time"], 1750000000123)
                self.assertEqual(data["deals"][0]["price"], "102.123456789")
                self.assertEqual([d["id"] for d in data["deals"]], [str(account + 4), "3"])
                self.assertFalse(data["moreDeals"])
                self.assertEqual(data["historyFrom"], start)
                self.assertEqual(min(low for low, _ in windows), start)
                self.assertTrue(all(high - low <= 7 * 86400000 for low, high in windows))
                truncated = True
                self.assertEqual((await client.get("/accounts/configured")).status_code, 503)
                token.ClearField("ctidTraderAccount")
                self.assertEqual((await client.get("/accounts/configured")).status_code, 403)


class InterventionTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_account_reports_non_dispatch_until_recovery(self):
        broker = Mock(intervene=AsyncMock())
        broker.intervene.return_value = {"status": "pending", "orderId": "5"}
        entry = Mock(
            environment="demo", available=False, host=Mock(broker_client=broker), read=AsyncMock()
        )
        app = FastAPI()
        app.state.container = Mock(accounts={"42": entry})
        app.include_router(accounts.router)
        data = dict(
            environment="demo",
            accountId="42",
            instrumentId="7",
            targetId="6",
            action="close",
            side="BUY",
            remaining="2.50",
            quantity="1.25",
            commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            client.headers["X-Account-Id"] = "42"
            result = await client.post("/accounts/actions", json=dict(data, environment="live"))
            self.assertEqual(result.status_code, 403)
            broker.intervene.assert_not_awaited()
            entry.read.return_value = None
            for entry.available in (False, True):
                result = await client.post("/accounts/actions", json=data)
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.headers.get("X-Broker-Dispatch"), "not-sent")
                broker.intervene.assert_not_awaited()
            entry.read.return_value = Mock(can_trade=True)
            result = await client.post("/accounts/actions", json=data)
            self.assertEqual(result.json()["status"], "pending")
            broker.intervene.assert_awaited_once()

    async def test_close_checks_current_exposure_and_reads_back_actual_fill(self):
        with patch.object(CtraderClient, "_create_client"):
            broker = CtraderClient(Mock(account_id="42", host_type="demo"))
        app = FastAPI()
        app.include_router(accounts.router)
        broker._app_authenticated.set()
        broker._authorized_accounts.add(42)
        access = Mock(can_trade=True)
        entry = Mock(
            environment="demo",
            available=True,
            host=Mock(broker_client=broker),
            read=AsyncMock(return_value=access),
        )
        app.state.container = Mock(accounts={"42": entry})
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        position = book.position.add(positionId=6, positionStatus=1)
        position.tradeData.symbolId = 7
        position.tradeData.tradeSide = 1
        position.tradeData.volume = 250
        symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
        symbols.symbol.add(symbolId=7, minVolume=10, stepVolume=5, maxVolume=500)
        history = api.ProtoOAOrderDetailsRes(ctidTraderAccountId=42)
        history.order.orderId = 5
        history.order.positionId = 6
        history.order.orderStatus = 2
        history.order.tradeData.symbolId = 7
        history.order.closingOrder = True
        sent = []
        failure = None

        async def send(request, **kwargs):
            if isinstance(request, api.ProtoOASymbolByIdReq) and failure == "symbol":
                raise TimeoutError
            if isinstance(request, api.ProtoOAReconcileReq) and failure == "book":
                return api.ProtoOAErrorRes(errorCode="ACCOUNT_NOT_AUTHORIZED")
            if kwargs.get("command_id") and failure == "reply":
                raise ValueError("Unreadable response")
            if isinstance(request, api.ProtoOAReconcileReq):
                return book
            if isinstance(request, api.ProtoOASymbolByIdReq):
                return symbols
            if isinstance(request, api.ProtoOAOrderDetailsReq):
                return history
            sent.append((request.positionId, request.volume, kwargs["command_id"]))
            event = api.ProtoOAExecutionEvent(
                ctidTraderAccountId=42, executionType="ORDER_ACCEPTED"
            )
            event.order.orderId = 5
            return event

        data = dict(
            environment="demo",
            accountId="42",
            instrumentId="7",
            targetId="6",
            action="close",
            side="BUY",
            remaining="2.50",
            quantity="1.25",
            commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
        )
        with patch.object(broker, "_send_request", send):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                client.headers["X-Account-Id"] = "42"
                for failure in ("symbol", "book"):
                    result = await client.post("/accounts/actions", json=data)
                    self.assertEqual(result.status_code, 409)
                    self.assertTrue(result.json()["detail"])
                    self.assertEqual(sent, [])
                failure = "reply"
                result = await client.post("/accounts/actions", json=data)
                self.assertEqual(result.json(), {"status": "unknown"})
                failure = None
                for quantity in ("1.251", "0.05", "1.21", "2.45", "2.55"):
                    result = await client.post(
                        "/accounts/actions", json=dict(data, quantity=quantity)
                    )
                    self.assertIn(result.status_code, (409, 422))
                result = await client.post("/accounts/actions", json=data)
                self.assertEqual(result.json(), {"status": "pending", "orderId": "5"})
                self.assertEqual(sent, [(6, 125, data["commandId"])])
                position.tradeData.volume = 125
                self.assertEqual(
                    (await client.post("/accounts/actions", json=data)).status_code, 409
                )
                access.can_trade = False
                result = await client.post("/accounts/actions", json=data)
                self.assertEqual(result.status_code, 403)
                query = dict(data, orderId="5")
                result = await client.post("/accounts/actions/readback", json=query)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["status"], "unknown")
                history.deal.add(dealId=8, orderId=5, positionId=6, symbolId=7, filledVolume=125)
                result = await client.post("/accounts/actions/readback", json=query)
                self.assertEqual(result.json()["status"], "confirmed")
                cancel = dict(data, action="cancel", targetId="5", quantity=None)
                result = await client.post("/accounts/actions/readback", json=cancel)
                self.assertEqual(result.json()["status"], "rejected")
                history.order.orderStatus = 5
                result = await client.post("/accounts/actions/readback", json=cancel)
                self.assertEqual(result.json()["status"], "confirmed")
                app.state.container.accounts.clear()
                result = await client.post("/accounts/actions/readback", json=query)
                self.assertEqual(result.status_code, 403)


class SessionRaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.object(CtraderClient, "_create_client"):
            broker = CtraderClient(Mock(account_id="42", host_type="demo", access_token="test"))
        broker._client.send.side_effect = lambda request, **kwargs: request
        app = FastAPI()
        app.include_router(accounts.router)
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        position = book.position.add(positionId=6)
        position.tradeData.symbolId = 7
        position.tradeData.tradeSide = 1
        position.tradeData.volume = 250
        book.order.add(orderId=6).tradeData.CopyFrom(position.tradeData)
        self.sent = []
        self.book = book
        self.token = "initial"
        broker.bind_account(42, lambda: self.token)
        self.broker = broker
        self.app = app

        entry = Mock(
            environment="demo", available=True, host=Mock(broker_client=broker), read=self.verify
        )
        app.state.container = Mock(accounts={"42": entry})

    def interrupt(self):
        if self.cause == "transport":
            self.broker._on_disconnected(self.broker._client, "test disconnect")
            return
        if self.cause == "rotation":
            self.token += "-new"
            return
        event = api.ProtoOAAccountDisconnectEvent(ctidTraderAccountId=42)
        if self.cause == "other":
            event.ctidTraderAccountId = 43
        if self.cause == "rights":
            event = api.ProtoOATraderUpdatedEvent(ctidTraderAccountId=42)
            event.trader.accessRights = 1
        if self.cause == "token":
            event = api.ProtoOAAccountsTokenInvalidatedEvent(ctidTraderAccountIds=[42])
        self.broker._on_message(self.broker._client, event)

    async def verify(self):
        if self.stage == "permission":
            self.interrupt()
        return Mock(can_trade=True)

    async def reply(self, request):
        if isinstance(request, api.ProtoOASymbolByIdReq):
            symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
            symbols.symbol.add(symbolId=7, minVolume=10, stepVolume=5, maxVolume=500)
            return symbols
        if isinstance(request, api.ProtoOAReconcileReq):
            if self.stage == "reconcile":
                self.interrupt()
                await asyncio.sleep(0)
                if self.cause == "reauthorized":
                    self.broker._authorized_accounts.add(42)
            return self.book
        self.sent.append(request)
        if self.stage == "reply":
            self.interrupt()
        result = api.ProtoOAExecutionEvent(ctidTraderAccountId=42, executionType="ORDER_ACCEPTED")
        result.order.orderId = 5
        return result

    async def test_interruptions_before_and_after_dispatch(self):
        self.broker._loop = asyncio.get_running_loop()
        async with AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            client.headers["X-Account-Id"] = "42"
            for action, quantity in (("close", "1.25"), ("cancel", None)):
                data = dict(
                    environment="demo",
                    accountId="42",
                    instrumentId="7",
                    targetId="6",
                    action=action,
                    side="BUY",
                    remaining="2.50",
                    quantity=quantity,
                    commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
                )
                for stage, cause in (
                    ("permission", "rights"),
                    ("reconcile", "disconnect"),
                    ("reconcile", "reauthorized"),
                    ("reconcile", "token"),
                    ("reconcile", "transport"),
                    ("reconcile", "rotation"),
                    ("reconcile", "rights"),
                    ("reconcile", "other"),
                    ("reply", "disconnect"),
                ):
                    self.sent.clear()
                    self.broker._app_authenticated.set()
                    self.broker._authorized_accounts.add(42)
                    with (
                        self.subTest(action=action, stage=stage, cause=cause),
                        patch.object(Protobuf, "extract", lambda message: message),
                        patch.object(self.broker, "_await_deferred", self.reply),
                    ):
                        self.stage, self.cause = stage, cause
                        result = await client.post("/accounts/actions", json=data)
                        if stage == "reply" or cause == "other":
                            self.assertEqual(len(self.sent), 1)
                            expected = "unknown" if stage == "reply" else "pending"
                            self.assertEqual(result.json()["status"], expected)
                        else:
                            self.assertEqual(self.sent, [])
                            self.assertEqual(result.status_code, 409)
                            self.assertTrue(result.json()["detail"])


if __name__ == "__main__":
    unittest.main()
