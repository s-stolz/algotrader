import unittest
from itertools import chain
from unittest.mock import AsyncMock

from app.infrastructure.account_events import AccountPublisher
from app.infrastructure.ctrader_symbol_cache import SymbolCache
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from redis.connection import Connection


class AccountEventsTests(unittest.IsolatedAsyncioTestCase):
    async def test_fill_precedes_removal_and_failed_publication_marks_gap(self):
        redis = AsyncMock()
        redis.xadd.return_value = b"10-1"
        feed = AccountPublisher(redis, "demo", 42, 17)
        self.addAsyncCleanup(feed.close)
        event = api.ProtoOAExecutionEvent(ctidTraderAccountId=42)
        event.deal.CopyFrom(
            type(event.deal)(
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
        event.order.orderId = 5
        event.order.orderStatus = 2
        event.order.utcLastUpdateTimestamp = 1750000000001
        await feed.checkpoint()
        feed.receive(event, SymbolCache())
        self.assertEqual(await feed.checkpoint(), "10-1")
        fill, removal = redis.xadd.await_args_list[1:3]
        key, fields = fill.args
        self.assertEqual(key, "account-events:v1:demo:42")
        self.assertEqual(fill.kwargs, {"maxlen": 17, "approximate": True})
        self.assertEqual(
            fields,
            {
                "kind": "deal",
                "id": "4",
                "orderId": "5",
                "positionId": "6",
                "instrumentId": "7",
                "side": "BUY",
                "quantity": "1.23",
                "price": "101.2",
                "time": "1750000000000",
            },
        )
        encoded = Connection().pack_command(
            "XADD", key, "MAXLEN", "~", "17", "*", *chain.from_iterable(fields.items())
        )
        self.assertLessEqual(sum(map(len, encoded)), 352)
        self.assertEqual(
            removal.args[1], dict(kind="removeOrder", id="5", time="1750000000001", status="filled")
        )
        event.order.clientOrderId = "command-42"
        event.deal.moneyDigits = 3
        event.deal.commission = -15
        feed.receive(event, SymbolCache())
        correlated = dict(fields, clientOrderId="command-42", commission="-0.015")
        detail = event.deal.closePositionDetail
        detail.grossProfit = 456
        detail.swap = -12
        detail.balance = 4200
        detail.balanceVersion = 2
        feed.receive(event, SymbolCache())
        await feed.checkpoint()
        self.assertEqual(
            [call.args[1] for call in redis.xadd.await_args_list[4:]],
            [
                correlated,
                dict(removal.args[1], clientOrderId="command-42"),
                dict(correlated, grossProfit="4.56", swap="-0.12"),
                dict(kind="balance", balance="42.00", version="2"),
                dict(removal.args[1], clientOrderId="command-42"),
                dict(kind="checkpoint"),
            ],
        )
        redis.xadd.side_effect = [OSError(), b"11-0", b"11-1"]
        feed.receive(api.ProtoOATraderUpdatedEvent(ctidTraderAccountId=42), SymbolCache())
        await feed.checkpoint()
        self.assertEqual(redis.xadd.await_args_list[-2].args[1], {"kind": "interrupted"})

    async def test_external_account_updates_only_include_event_fields(self):
        redis = AsyncMock()
        redis.xadd.return_value = b"5-1"
        feed = AccountPublisher(redis, "live", 42, 10000)
        self.addAsyncCleanup(feed.close)
        await feed.checkpoint()
        event = api.ProtoOAExecutionEvent(ctidTraderAccountId=42)
        event.position.positionId = 9
        event.position.positionStatus = 1
        event.position.price = 101.2
        event.position.stopLoss = 99.68
        event.position.takeProfit = 104.24
        event.position.utcLastUpdateTimestamp = 101
        event.position.tradeData.symbolId = 7
        event.position.tradeData.volume = 123
        event.position.tradeData.tradeSide = 1
        event.order.tradeData.CopyFrom(event.position.tradeData)
        event.order.orderId = 8
        event.order.orderStatus = 1
        event.order.utcLastUpdateTimestamp = 101
        event.order.limitPrice = 101.2
        event.order.clientOrderId = "command-8"
        event.depositWithdraw.balance = 4210
        event.depositWithdraw.balanceVersion = 5
        feed.receive(event, SymbolCache())
        event.ClearField("depositWithdraw")
        event.ClearField("order")
        event.position.positionStatus = 2
        feed.receive(event, SymbolCache())
        await feed.checkpoint()
        row = dict(instrumentId="7", side="BUY", quantity="1.23", price="101.2", time="101")
        self.assertEqual(
            [call.args[1] for call in redis.xadd.await_args_list[1:]],
            [
                dict(row, kind="order", id="8", clientOrderId="command-8"),
                dict(row, kind="position", id="9", stopLoss="99.68", takeProfit="104.24"),
                dict(kind="balance", balance="42.10", version="5"),
                dict(kind="removePosition", id="9", time="101"),
                dict(kind="checkpoint"),
            ],
        )
