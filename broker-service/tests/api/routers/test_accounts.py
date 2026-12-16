from __future__ import annotations

import asyncio
import sys
import unittest
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.api.dependencies import get_account_service
from app.api.routers import accounts
from app.application.services.account_service import AccountService
from app.domain.models import Account
from app.domain.value_objects import SymbolDescriptor, SymbolId
from app.infrastructure.account_events import AccountPublisher
from app.infrastructure.ctrader_client import CtraderClient, Protobuf
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAAccountType
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, HTTPStatusError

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
        await self.check_snapshot("demo")

    async def test_live_snapshot_correlates_orders_and_conversion_quotes(self):
        await self.check_snapshot("live")

    async def check_snapshot(self, environment):
        account = 9007199254740993
        token = api.ProtoOAGetAccountListByAccessTokenRes(permissionScope="SCOPE_VIEW")
        token.ctidTraderAccount.add(ctidTraderAccountId=account, isLive=environment == "live")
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
        symbols.symbol.add(symbolId=7, symbolName="BTCUSD", quoteAssetId=1, enabled=True)
        symbols.symbol.add(symbolId=8, symbolName="GBPEUR", quoteAssetId=3, enabled=True)
        symbols.symbol.add(symbolId=10, symbolName="AUDEUR", quoteAssetId=3, enabled=True)
        routes = {
            (environment, str(account), "8", "GBPEUR"),
            (environment, "42", "10", "AUDEUR"),
            (environment, str(account), "7", "BTCUSD"),
        }
        self.enterContext(patch("app.infrastructure.demo_orders.VERIFIED_ROUTES", routes))
        conversion = api.ProtoOASymbolsForConversionRes(ctidTraderAccountId=account)
        conversion.symbol.add(symbolId=9, baseAssetId=1, quoteAssetId=3)
        spots = []
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=account)
        position = book.position.add(
            positionId=account + 2,
            price=102.123456789,
            usedMargin=123,
            moneyDigits=2,
            stopLoss=101.12,
            takeProfit=104.13,
        )
        position.tradeData.symbolId = 2
        position.tradeData.volume = 1234
        position.tradeData.tradeSide = 1
        order = book.order.add(
            orderId=7, limitPrice=100, executedVolume=123, clientOrderId="active"
        )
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
            orderId=101,
            positionId=6,
            symbolId=2,
            filledVolume=123,
            executionTimestamp=1750000000123,
            executionPrice=102.123456789,
        )
        orders = api.ProtoOAOrderListRes(ctidTraderAccountId=account)
        orders.order.add(
            orderId=101, clientOrderId="entry", positionId=6, orderType="STOP_LOSS_TAKE_PROFIT"
        )
        replies = dict(
            OrderList=orders,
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
                Mock(account_id=str(account), host_type=environment, access_token="test")
            )
        redis = AsyncMock()
        redis.xadd.return_value = "1-0"
        broker.publishers[account] = AccountPublisher(redis, environment, account, 17)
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
                self.assertEqual(data["positions"][0]["stopLoss"], "101.12")
                self.assertEqual(data["positions"][0]["takeProfit"], "104.13")
                self.assertEqual(
                    data["valuation"],
                    dict(
                        costs="-0.0033",
                        digits=3,
                        routes={"2": ["-9"], "7": [], "8": ["-9"]},
                        margins={str(account + 2): "1.23"},
                        marginMode="MAX",
                        quoteFrom=broker.publishers[account].quote_from,
                    ),
                )
                self.assertCountEqual(spots, [2, 7, 8, 9])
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
                        f"account-quotes:v1:{environment}:{account}:9",
                        dict(b="1.2", a="1.25", t="1750000000000"),
                    ),
                )
                self.assertEqual(data["orders"][0]["quantity"], "11.11")
                self.assertEqual(data["deals"][0]["id"], str(account + 4))
                self.assertEqual(data["deals"][0]["clientOrderId"], "entry")
                self.assertEqual(data["deals"][0]["protectionExit"], "1")
                self.assertNotIn("protectionExit", data["deals"][1])
                self.assertEqual(data["deals"][0]["time"], 1750000000123)
                self.assertEqual(data["deals"][0]["price"], "102.123456789")
                self.assertEqual([d["id"] for d in data["deals"]], [str(account + 4), "3"])
                self.assertFalse(data["moreDeals"])
                self.assertEqual(data["historyFrom"], start)
                self.assertEqual(min(low for low, _ in windows), start)
                self.assertTrue(all(high - low <= 7 * 86400000 for low, high in windows))
                self.assertEqual(data["orders"][0]["clientOrderId"], "active")
                duplicate = deals.deal.add()
                duplicate.CopyFrom(deals.deal[0])
                duplicate.commission = -15
                repeated = (await client.get("/accounts/configured")).raise_for_status().json()
                self.assertEqual(len(repeated["deals"]), 1)
                duplicate.filledVolume = 0
                self.assertEqual((await client.get("/accounts/configured")).status_code, 503)
                duplicate.filledVolume = 123
                duplicate.orderId = 102
                self.assertEqual((await client.get("/accounts/configured")).status_code, 503)
                deals.ClearField("deal")
                position.stopLoss = 98.25
                rejected = orders.order.add(
                    orderId=102,
                    clientOrderId="lost",
                    orderStatus="ORDER_STATUS_REJECTED",
                    utcLastUpdateTimestamp=1750000000200,
                )
                rejected.tradeData.CopyFrom(position.tradeData)
                snapshot = (await client.get("/accounts/configured")).raise_for_status().json()
                self.assertEqual(snapshot["deals"], [])
                self.assertEqual(snapshot["protections"][str(account + 2)]["stopLoss"], "98.25")
                last = snapshot["orderHistory"][-1]
                self.assertEqual(last["status"], "ORDER_STATUS_REJECTED")
                self.assertEqual(last["quantity"], "12.34")
                self.assertEqual(last["clientOrderId"], "lost")
                conflict = orders.order.add()
                conflict.CopyFrom(rejected)
                conflict.executedVolume = 123
                self.assertEqual((await client.get("/accounts/configured")).status_code, 503)
                del orders.order[-1]
                truncated = True
                self.assertEqual((await client.get("/accounts/configured")).status_code, 503)
                token.ClearField("ctidTraderAccount")
                self.assertEqual((await client.get("/accounts/configured")).status_code, 403)


class DemoOrderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch.object(CtraderClient, "_create_client"):
            broker = CtraderClient(Mock(account_id="42", host_type="demo", access_token="test"))
        broker._app_authenticated.set()
        broker._authorized_accounts.add(42)
        broker.bind_account(42, lambda: "test")
        broker._symbol_cache_for(42).store_descriptor(SymbolDescriptor(SymbolId(7), "BTCUSD", True))
        self.now = 1_750_000_000_000
        self.enterContext(patch("app.infrastructure.demo_orders.time")).time_ns.side_effect = (
            lambda: self.now * 1_000_000
        )
        self.broker = broker
        self.quote()
        broker._loop = asyncio.get_running_loop()
        self.before_write = Mock()
        self.queue_delay = self.response_delay = 0
        self.sent = []
        broker._client.send.side_effect = lambda request, **kwargs: request
        self.enterContext(patch.object(broker, "_await_deferred", self.reply))
        self.enterContext(patch.object(Protobuf, "extract", lambda message: message))
        self.account = Account(
            account_id=42,
            mode="hedged",
            permission_scope="SCOPE_TRADE",
            access_rights="FULL_ACCESS",
        )
        self.entry = Mock(
            environment="demo",
            available=True,
            host=Mock(broker_client=broker),
            read=AsyncMock(return_value=self.account),
        )
        app = FastAPI()
        app.include_router(accounts.router)
        self.entries = {"42": self.entry}
        app.state.container = Mock(accounts=self.entries)
        self.client = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        )
        self.client.headers["X-Account-Id"] = "42"
        self.command = dict(
            account_id="42",
            instrument_id="7",
            boundary_ms=self.now,
            side="BUY",
            quantity="0.05",
            close_id=None,
            command_id="c07962e3-1d9a-4586-be7c-dba86233102c",
        )

    def quote(self, age=0):
        self.broker.quotes.observe(
            api.ProtoOASpotEvent(
                ctidTraderAccountId=42,
                symbolId=7,
                bid=10100000,
                ask=10200000,
                timestamp=self.now - age,
            ),
            self.broker._transport_session(42),
        )

    async def reply(self, request):
        if isinstance(request, api.ProtoOAExpectedMarginReq):
            self.assertEqual(list(request.volume), [5])
            response = api.ProtoOAExpectedMarginRes(ctidTraderAccountId=42, moneyDigits=3)
            response.margin.add(volume=5, buyMargin=1234, sellMargin=1356)
            return response
        if isinstance(request, api.ProtoOASymbolByIdReq):
            symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
            symbols.symbol.add(symbolId=7, digits=2, minVolume=5, stepVolume=5, maxVolume=100)
            return symbols
        if isinstance(request, api.ProtoOAReconcileReq):
            book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
            trade = book.position.add(positionId=6).tradeData
            trade.symbolId, trade.tradeSide, trade.volume = 7, 1, 5
            return book
        self.now += self.queue_delay
        self.before_write()
        if request.cancel_before_write():
            raise TimeoutError
        self.sent.append(request.message)
        self.now += self.response_delay
        result = api.ProtoOAExecutionEvent(ctidTraderAccountId=42, executionType="ORDER_ACCEPTED")
        result.order.orderId = 4 + len(self.sent)
        return result

    async def test_sizing_reads_current_limits_and_side_margin_without_placing_an_order(self):
        url = "/accounts/demo-orders"
        probe = dict(self.command, quantity="0", sizing_check="market")
        market = await self.client.post(url, params={"check": True}, json=probe)
        self.assertEqual(
            market.raise_for_status().json(),
            dict(
                tick_size="0.01",
                bid="101",
                ask="102",
                min_volume="0.05",
                max_volume="1",
                step_volume="0.05",
            ),
        )
        for side, margin in (("BUY", "1.234"), ("SELL", "1.356")):
            command = dict(self.command, side=side, sizing_check="margin")
            check = await self.client.post(url, params={"check": True}, json=command)
            self.assertEqual(check.raise_for_status().json()["margin"], margin)
            self.assertEqual((await self.client.post(url, json=command)).status_code, 409)
        self.assertEqual(self.sent, [])

    async def test_queued_orders_require_the_latest_quote_to_match_the_verified_tick(self):
        for close_id, side in ((None, "BUY"), ("6", "SELL")):
            for price, allowed in ((10100001, False), (10101000, True)):
                with self.subTest(close_id=close_id, price=price):
                    self.sent.clear()
                    self.quote()
                    update = api.ProtoOASpotEvent(
                        ctidTraderAccountId=42, symbolId=7, bid=price, timestamp=self.now
                    )
                    self.before_write.side_effect = lambda event=update: self.broker.quotes.observe(
                        event, self.broker._transport_session(42)
                    )
                    response = await self.client.post(
                        "/accounts/demo-orders",
                        json=dict(self.command, close_id=close_id, side=side),
                    )
                    self.assertEqual(len(self.sent), int(allowed))
                    self.assertEqual(response.status_code, 200 if allowed else 409)

    async def test_delayed_side_cannot_uncross_a_queued_order_or_enable_a_new_check(self):
        url = "/accounts/demo-orders"

        def spot(age, **price):
            event = api.ProtoOASpotEvent(
                ctidTraderAccountId=42, symbolId=7, timestamp=self.now - age, **price
            )
            self.broker._on_message(self.broker._client, event)

        def delayed_bid():
            spot(0, bid=10300000)
            spot(1000, bid=10100000)

        def delayed_ask():
            spot(0, ask=10000000)
            spot(1000, ask=10200000)

        for change, close_id, side in ((delayed_bid, None, "BUY"), (delayed_ask, "6", "SELL")):
            with self.subTest(side=side):
                self.sent.clear()
                self.before_write.side_effect = change
                payload = dict(self.command, close_id=close_id, side=side)
                self.assertEqual((await self.client.post(url, json=payload)).status_code, 409)
                self.assertEqual(self.sent, [])
                check = await self.client.post(url, params={"check": "true"}, json=payload)
                self.assertEqual(check.status_code, 409)
                self.before_write.side_effect = None
                self.now += 1
                self.quote()
                self.assertEqual((await self.client.post(url, json=payload)).status_code, 200)
                self.assertEqual(len(self.sent), 1)

    async def test_transport_checks_received_spot_before_async_tick_delivery(self):
        update = api.ProtoOASpotEvent(
            ctidTraderAccountId=42, symbolId=7, ask=10200001, timestamp=self.now
        )
        self.before_write.side_effect = lambda: self.broker._on_message(self.broker._client, update)
        response = await self.client.post("/accounts/demo-orders", json=self.command)
        self.assertEqual(self.sent, [])
        self.assertEqual(response.status_code, 409)

    async def test_demo_admission_cannot_outlive_its_account_or_instrument_review(self):
        rights = api.ProtoOATraderUpdatedEvent(ctidTraderAccountId=42)
        rights.trader.accessRights = 1
        mode = api.ProtoOATraderUpdatedEvent(ctidTraderAccountId=42)
        mode.trader.accountType = ProtoOAAccountType.Value("NETTED")
        symbol = api.ProtoOASymbolChangedEvent(ctidTraderAccountId=42, symbolId=[7])
        disconnect = api.ProtoOAAccountDisconnectEvent(ctidTraderAccountId=42)

        async def change_during_verification(request):
            if isinstance(request, api.ProtoOASymbolByIdReq):
                self.broker._on_message(self.broker._client, change)
            return await self.reply(request)

        with patch.object(self.broker, "_await_deferred", change_during_verification):
            for check in ("true", "false"):
                for change in (rights, mode, symbol, disconnect):
                    with self.subTest(check=check, change=change):
                        self.broker._authorized_accounts.add(42)
                        self.quote()
                        response = await self.client.post(
                            "/accounts/demo-orders", params={"check": check}, json=self.command
                        )
                        self.assertEqual(self.sent, [])
                        self.assertEqual(response.status_code, 409)

    async def test_queued_order_is_canceled_if_its_instrument_or_account_mode_changes(self):
        mode = api.ProtoOATraderUpdatedEvent(ctidTraderAccountId=42)
        mode.trader.accountType = ProtoOAAccountType.Value("NETTED")
        symbol = api.ProtoOASymbolChangedEvent(ctidTraderAccountId=42, symbolId=[7])
        cache = self.broker._symbol_cache_for(42)
        for change in (
            lambda: self.broker._on_message(self.broker._client, mode),
            lambda: self.broker._on_message(self.broker._client, symbol),
            lambda: cache.store_descriptor(SymbolDescriptor(SymbolId(7), "BTCUSD", False)),
        ):
            with self.subTest(change=change):
                self.sent.clear()
                self.before_write.side_effect = change
                response = await self.client.post("/accounts/demo-orders", json=self.command)
                self.assertEqual(self.sent, [])
                self.assertEqual(response.status_code, 409)

    async def test_expired_quote_or_boundary_blocks_dispatch_but_preserves_acknowledgement(self):
        for age, offset in ((9900, 0), (0, 29900)):
            for before in (True, False):
                with self.subTest(age=age, offset=offset, before=before):
                    self.sent.clear()
                    self.now += age
                    self.quote(age)
                    self.queue_delay = 200 if before else 0
                    self.response_delay = 0 if before else 200
                    response = await self.client.post(
                        "/accounts/demo-orders",
                        json=dict(
                            self.command, boundary_ms=self.now - offset, close_id="6", side="SELL"
                        ),
                    )
                    if before:
                        self.assertEqual(self.sent, [])
                        self.assertEqual(response.status_code, 409)
                    else:
                        self.assertEqual(len(self.sent), 1)
                        self.assertIsInstance(self.sent[0], api.ProtoOAClosePositionReq)
                        self.assertEqual(response.json(), {"status": "pending", "order_id": "5"})

    async def test_delayed_close_acknowledgement_links_the_deal_and_allows_a_fresh_signal(self):
        live = Path(__file__).resolve().parents[4] / "live-trading-service"
        strategy = live.parent / "libs/strategy_engine/src"
        with patch.object(sys, "path", [str(live / "src"), str(strategy), *sys.path]):
            demo = import_module("live_trading.execution.demo_execution")
            signals = import_module("domain.enums").StrategySignal

        def decide(signal, target):
            execution.decide(
                SimpleNamespace(
                    boundary_ms=self.now, signal=signal, target_quantity=target, protection=None
                )
            )

        fills = []

        async def request(method, url, **kwargs):
            if url == "http://test/accounts/demo-orders":
                response = await self.client.request(method, url, **kwargs)
                return response.raise_for_status().json()
            if "fill" in kwargs["json"]:
                fills.append(kwargs["json"]["fill"])
                return {"status": "filled"}
            return {"status": "pending"}

        directory = SimpleNamespace(broker_url="http://test", request=request)
        settings = dict(
            sizing=dict(mode="units", leverage="1", value="0.05"),
            stop_loss=dict(mode="none"),
            take_profit=dict(mode="none"),
        )
        bot = dict(instrument_id="7", configuration=dict(execution=settings))
        execution = demo.DemoExecution(directory, bot, "42", AsyncMock())
        with patch.object(demo, "time") as clock:
            clock.time_ns.return_value = self.now * 1_000_000
            await execution.verify()
        positions, deals = [], []
        view: dict = dict(mode="HEDGED", permission="Trading", positions=positions, deals=deals)
        view.update(equity="100", freeMargin="50", time=self.now, currency="USD")
        self.enterContext(patch.object(demo, "time")).time_ns.side_effect = lambda: (
            self.now * 1_000_000
        )
        runtime = Mock(
            listeners=set(), manual_closes=set(), demo_tasks={}, generation=1, closing=False
        )
        runtime.book.estimate = None
        runtime.current_view.return_value = view
        execution.start(Mock(runtime=runtime, run={"execution_id": 1}, url="/run", stopped=False))
        self.addCleanup(execution.task.cancel)

        async def wait_for_count(items, count):
            async with asyncio.timeout(1):
                while len(items) < count:
                    await asyncio.sleep(0.001)

        decide(signals.LONG, 1)
        await wait_for_count(self.sent, 1)
        self.assertEqual(self.sent[0].volume, 5)
        positions.append(dict(id="6", instrumentId="7", side="BUY", quantity="0.05"))
        deal = dict(
            id="12",
            instrumentId="7",
            positionId="6",
            orderId="5",
            side="BUY",
            price="101.20",
            quantity="0.05",
            time=self.now,
        )
        deals.insert(0, deal)
        execution.account_changed()
        await wait_for_count(fills, 1)

        self.now += 300000
        self.quote(9900)
        self.response_delay = 200
        decide(signals.FLAT, 0)
        await wait_for_count(self.sent, 2)
        self.assertIsInstance(self.sent[1], api.ProtoOAClosePositionReq)
        positions.clear()
        deals.insert(0, dict(deal, id="13", orderId="6", side="SELL", time=self.now))
        execution.account_changed()
        await wait_for_count(fills, 2)
        self.assertEqual((fills[1]["deal_id"], fills[1]["order_id"]), ("13", "6"))

        self.now += 299800
        self.quote()
        decide(signals.SHORT, -1)
        await wait_for_count(self.sent, 3)
        self.assertIsInstance(self.sent[2], api.ProtoOANewOrderReq)
        self.assertEqual(self.sent[2].tradeSide, 2)

    async def test_partial_bot_close_requires_the_reviewed_residual_and_position_size(self):
        async def position(request):
            result = await self.reply(request)
            if isinstance(result, api.ProtoOAReconcileRes):
                result.position[0].tradeData.volume = 15
            return result

        url = "/accounts/demo-orders"
        command = dict(self.command, side="SELL", close_id="6")
        with patch.object(self.broker, "_await_deferred", position):
            for size in ("0.10", "0.12", "0.04"):
                response = await self.client.post(url, json=dict(command, position_quantity=size))
                self.assertEqual(response.status_code, 409)
            self.assertEqual(self.sent, [])
            response = await self.client.post(url, json=dict(command, position_quantity="0.15"))
            response.raise_for_status()
            [close] = self.sent
            self.assertIsInstance(close, api.ProtoOAClosePositionReq)
            self.assertEqual((close.positionId, close.volume), (6, 5))

    async def test_disabled_short_selling_blocks_new_shorts_but_permits_long_exits(self):
        async def disable_shorts(request):
            result = await self.reply(request)
            if isinstance(result, api.ProtoOASymbolByIdRes):
                result.symbol[0].enableShortSelling = False
            return result

        url = "/accounts/demo-orders"
        sell = dict(self.command, side="SELL")
        with patch.object(self.broker, "_await_deferred", disable_shorts):
            entry = await self.client.post(url, json=sell)
            self.assertEqual(entry.status_code, 409)
            self.assertEqual(self.sent, [])
            close = await self.client.post(url, json=dict(sell, close_id="6"))
            self.assertEqual(close.status_code, 200)
            self.assertEqual(len(self.sent), 1)
            self.assertIsInstance(self.sent[0], api.ProtoOAClosePositionReq)

    async def test_netted_demo_requires_verified_pair_at_preflight_and_dispatch(self):
        live = Path(__file__).resolve().parents[4] / "live-trading-service"
        strategy = live.parent / "libs/strategy_engine/src"
        self.enterContext(patch.object(sys, "path", [str(live / "src"), str(strategy), *sys.path]))
        demo = import_module("live_trading.execution.demo_execution")

        async def request(method, url, **kwargs):
            result = await self.client.request(method, url, **kwargs)
            return result.raise_for_status().json()

        self.entry.read.return_value = replace(self.account, mode="netted")
        directory = SimpleNamespace(broker_url="http://test", request=request)
        bot = dict(
            instrument_id="7",
            configuration=dict(
                strategy_id="sma_crossover",
                strategy_version=2,
                symbol="BTCUSD",
                timeframe="M5",
                execution=dict(
                    sizing=dict(mode="units", leverage="1", value="0.05"),
                    stop_loss=dict(mode="none"),
                    take_profit=dict(mode="none"),
                ),
            ),
        )
        view = dict(environment="demo", mode="NETTED", accountId="42", deals=[])
        pair = {("42", "7")}
        self.enterContext(patch.object(demo, "VERIFIED_NETTED", pair))
        self.enterContext(patch.object(demo, "time")).time_ns.return_value = self.now * 1_000_000
        with patch.object(accounts, "VERIFIED_NETTED", pair, create=True):
            execution = await demo.prepare_demo(True, directory, bot, view, AsyncMock(), set())
            self.assertEqual(execution.market["tick_size"], "0.01")
            self.assertEqual(self.sent, [])
            command = dict(execution.command(self.now, "BUY"), quantity="0.05")
            result = await execution.broker(command)
            self.assertEqual(result["status"], "pending")
            self.assertEqual(len(self.sent), 1)
        for check in (True, False):
            for pair in (set(), {("43", "7")}, {("42", "8")}):
                with patch.object(accounts, "VERIFIED_NETTED", pair, create=True):
                    response = await self.client.post(
                        "/accounts/demo-orders",
                        params={"check": check},
                        json=dict(command, netted=True),
                    )
                    self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.sent), 1)

    async def test_verified_routes_isolate_simultaneous_commands_and_readback(self):
        live = Path(__file__).resolve().parents[4] / "live-trading-service"
        strategy = live.parent / "libs/strategy_engine/src"
        self.enterContext(patch.object(sys, "path", [str(live / "src"), str(strategy), *sys.path]))
        demo = import_module("live_trading.execution.demo_execution")
        self.enterContext(patch.object(demo, "time")).time_ns.return_value = self.now * 1_000_000
        with patch.object(CtraderClient, "_create_client"):
            second = CtraderClient(Mock(account_id="43", host_type="live", access_token="test"))
        second._app_authenticated.set()
        second._authorized_accounts.add(43)
        second.bind_account(43, lambda: "test")
        second._loop = asyncio.get_running_loop()
        second._client.send.side_effect = lambda request, **kwargs: request
        self.entries["43"] = Mock(
            environment="live",
            available=True,
            host=Mock(broker_client=second),
            read=AsyncMock(return_value=replace(self.account, account_id=43, is_live=True)),
        )
        routes = {("demo", "42", "8", "EURJPY"), ("live", "43", "7", "BTCUSD")}
        for environment, account, instrument, symbol in routes:
            broker = second if environment == "live" else self.broker
            broker._symbol_cache_for(int(account)).store_descriptor(
                SymbolDescriptor(SymbolId(int(instrument)), symbol, True)
            )
            broker.quotes.observe(
                api.ProtoOASpotEvent(
                    ctidTraderAccountId=int(account),
                    symbolId=int(instrument),
                    bid=20100000,
                    ask=20200000,
                    timestamp=self.now,
                ),
                broker._transport_session(int(account)),
            )

        async def reply(request):
            if isinstance(request, api.ProtoOASymbolByIdReq):
                response = api.ProtoOASymbolByIdRes(ctidTraderAccountId=request.ctidTraderAccountId)
                response.symbol.add(
                    symbolId=request.symbolId[0], digits=2, minVolume=5, stepVolume=5, maxVolume=100
                )
                return response
            self.assertFalse(request.cancel_before_write())
            self.sent.append(request.message)
            result = api.ProtoOAExecutionEvent(
                ctidTraderAccountId=request.message.ctidTraderAccountId,
                executionType="ORDER_ACCEPTED",
            )
            result.order.orderId = 12
            return result

        for broker in (self.broker, second):
            self.enterContext(patch.object(broker, "_await_deferred", reply))

        async def request(method, url, **kwargs):
            result = await self.client.request(method, url, **kwargs)
            return result.raise_for_status().json()

        directory = SimpleNamespace(broker_url="http://test", request=request)

        async def dispatch(environment, account, instrument, symbol):
            bot = dict(
                instrument_id=instrument,
                environment=environment,
                account_id=account,
                configuration=dict(
                    strategy_id="sma_crossover",
                    strategy_version=2,
                    symbol=symbol,
                    timeframe="M5",
                    execution=dict(
                        sizing=dict(mode="units", leverage="1", value="0.05"),
                        stop_loss=dict(mode="none"),
                        take_profit=dict(mode="none"),
                    ),
                ),
            )
            view = dict(
                environment=environment, mode="HEDGED", accountId=account, permission="Trading"
            )
            recover = AsyncMock()
            execution = await demo.prepare_demo(True, directory, bot, view, recover, {})
            self.assertEqual(
                execution.market["ask"], "102" if (account, instrument) == ("42", "7") else "202"
            )
            command = dict(execution.command(self.now, "BUY"), quantity="0.05")
            self.assertEqual((await execution.broker(command))["status"], "pending")
            execution.runtime = Mock()
            await execution.ensure_account_view(True)
            recover.assert_awaited_once_with(environment, account, refresh=True)
            return execution, command

        self.enterContext(patch.object(demo, "VERIFIED_ROUTES", routes, create=True))
        with patch("app.infrastructure.demo_orders.VERIFIED_ROUTES", routes, create=True):
            deliveries = await asyncio.gather(
                dispatch("demo", "42", "7", "BTCUSD"),
                dispatch("demo", "42", "8", "EURJPY"),
                dispatch("live", "43", "7", "BTCUSD"),
            )
        self.assertCountEqual(
            [(m.ctidTraderAccountId, m.symbolId) for m in self.sent], [(42, 7), (42, 8), (43, 7)]
        )
        for execution, command in deliveries[1:]:
            with self.assertRaises(HTTPStatusError) as rejected:
                await execution.broker(command)
            self.assertEqual(rejected.exception.response.status_code, 403)
        self.assertEqual(len(self.sent), 3)

    async def test_only_a_confirmed_hedged_demo_command_dispatches(self):
        url = "/accounts/demo-orders"
        check = await self.client.post(url, params={"check": "true"}, json=self.command)
        self.assertEqual(check.raise_for_status().json(), {"tick_size": "0.01"})
        mismatch = await self.client.post(url, json=dict(self.command, account_id="43"))
        self.assertEqual(mismatch.status_code, 403)
        self.entry.environment = "live"
        self.assertEqual((await self.client.post(url, json=self.command)).status_code, 403)
        self.entry.environment = "demo"
        for change in (
            dict(account_id=43),
            dict(mode="netted"),
            dict(is_live=True),
            dict(permission_scope="SCOPE_VIEW"),
        ):
            with self.subTest(change=change):
                self.entry.read.return_value = replace(self.account, **change)
                self.assertEqual((await self.client.post(url, json=self.command)).status_code, 403)
        self.assertEqual(self.sent, [])
        self.entry.read.return_value = self.account
        response = await self.client.post(url, json=self.command)
        self.assertEqual(response.raise_for_status().json(), {"status": "pending", "order_id": "5"})
        self.assertEqual(len(self.sent), 1)
        order = self.sent[0]
        self.assertIsInstance(order, api.ProtoOANewOrderReq)
        self.assertEqual((order.ctidTraderAccountId, order.symbolId, order.volume), (42, 7, 5))
        self.assertEqual(order.clientOrderId, self.command["command_id"])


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
