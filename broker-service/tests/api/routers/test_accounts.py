from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.api.dependencies import get_account_service
from app.api.routers import accounts
from app.application.services.account_service import AccountService
from app.infrastructure.ctrader_client import CtraderClient
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .fakes import FakeAccountService


class AccountsRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_accounts(self) -> None:
        response = await accounts.list_accounts(FakeAccountService())
        self.assertIn("account_id", response[0])


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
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
        symbols.symbol.add(symbolId=2, symbolName="BTCUSD")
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
        pnl.positionUnrealizedPnL.add(positionId=account + 2, netUnrealizedPnL=-123)
        deals = api.ProtoOADealListRes(ctidTraderAccountId=account)
        deals.deal.add(
            dealId=account + 4,
            symbolId=2,
            filledVolume=123,
            executionTimestamp=1750000000123,
            executionPrice=102.123456789,
        )
        replies = dict(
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
                self.assertEqual(data["positions"][0]["symbol"], "BTCUSD")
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


if __name__ == "__main__":
    unittest.main()
