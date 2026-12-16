import time
import unittest
from uuid import uuid4

from app.infrastructure.demo_orders import DemoOrder, Quotes
from ctrader_open_api.messages import OpenApiMessages_pb2 as api


class DemoOrdersTests(unittest.IsolatedAsyncioTestCase):
    async def test_quote_times_are_independent_per_side_and_session(self):
        now = time.time_ns() // 1_000_000
        quotes = Quotes()
        command = DemoOrder(
            account_id="42",
            instrument_id="7",
            side="BUY",
            quantity="0.05",
            command_id=uuid4(),
            boundary_ms=now,
        )

        def observe(session, age, **prices):
            quotes.observe(
                api.ProtoOASpotEvent(
                    ctidTraderAccountId=42, symbolId=7, timestamp=now - age, **prices
                ),
                session,
            )

        observe("previous", 0, bid=10100000, ask=10200000)
        observe("current", 100, bid=10100000)
        self.assertFalse(quotes.ready(command, "current", 2))
        observe("current", 500, ask=10200000)
        self.assertTrue(quotes.ready(command, "current", 2))
        observe("current", 200, bid=9900000, ask=10000000)
        self.assertFalse(quotes.ready(command, "current", 2))
        observe("current", 100, bid=9900000)
        self.assertTrue(quotes.ready(command, "current", 2))

    async def test_whole_prices_do_not_substitute_for_missing_tick_precision(self):
        now = time.time_ns() // 1_000_000
        quotes = Quotes()
        quotes.observe(
            api.ProtoOASpotEvent(
                ctidTraderAccountId=42, symbolId=7, bid=10100000, ask=10200000, timestamp=now
            ),
            "session",
        )
        command = DemoOrder(
            account_id="42",
            instrument_id="7",
            side="BUY",
            quantity="0.05",
            command_id=uuid4(),
            boundary_ms=now,
        )
        symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
        symbol = symbols.symbol.add(symbolId=7, minVolume=5, maxVolume=100, stepVolume=5)

        async def send(request):
            return symbols

        with self.assertRaises(ValueError):
            await command.verify(send, quotes, "session")
        symbol.digits = 0
        self.assertEqual(await command.verify(send, quotes, "session"), 0)

    async def test_only_fresh_two_sided_tradable_quotes_allow_a_representable_order(self):
        now = time.time_ns() // 1_000_000
        quotes = Quotes()
        command = DemoOrder(
            account_id="42",
            instrument_id="7",
            side="BUY",
            quantity="0.05",
            command_id=uuid4(),
            boundary_ms=now,
        )
        requests = []
        error = None
        symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
        symbol = symbols.symbol.add(symbolId=7, digits=2, minVolume=5, maxVolume=100, stepVolume=5)

        async def send(request, **kwargs):
            if isinstance(request, api.ProtoOASymbolByIdReq):
                return symbols
            requests.append((request, kwargs))
            if error:
                return error
            event = api.ProtoOAExecutionEvent(ctidTraderAccountId=42)
            event.order.orderId = 19
            return event

        def ready():
            return quotes.ready(command, "session", 2)

        for bid, ask, timestamp in (
            (0, 10200000, now),
            (10100000, 10200000, now - 30000),
            (10200000, 10100000, now),
        ):
            quotes.observe(
                api.ProtoOASpotEvent(
                    ctidTraderAccountId=42, symbolId=7, bid=bid, ask=ask, timestamp=timestamp
                ),
                "session",
            )
            self.assertFalse(ready())
        quotes.observe(
            api.ProtoOASpotEvent(
                ctidTraderAccountId=42, symbolId=7, bid=10100000, ask=10200000, timestamp=now
            ),
            "session",
        )
        self.assertTrue(ready())
        self.assertFalse(quotes.ready(command, "previous", 2))
        symbol.stepVolume = 2
        with self.assertRaises(ValueError):
            await command.submit(send, quotes, "session")
        symbol.stepVolume = 5
        result = await command.submit(send, quotes, "session")
        self.assertEqual(result, dict(status="pending", order_id="19"))
        self.assertEqual(len(requests), 1)
        request, kwargs = requests[0]
        self.assertEqual(request.clientOrderId, str(command.command_id))
        self.assertEqual(kwargs["command_id"], request.clientOrderId)
        self.assertEqual((request.volume, request.symbolId, request.tradeSide), (5, 7, 1))

        protected = command.model_copy(update=dict(stop_distance="1.52", target_distance="3.04"))
        await protected.submit(send, quotes, "session")
        entry = requests[-1][0]
        self.assertEqual((entry.relativeStopLoss, entry.relativeTakeProfit), (152000, 304000))
        self.assertEqual(entry.volume, 5)
        with self.assertRaises(ValueError):
            await protected.model_copy(update=dict(stop_distance="1.521")).submit(
                send, quotes, "session"
            )
        self.assertEqual(len(requests), 2)

        error = api.ProtoOAOrderErrorEvent(ctidTraderAccountId=43, errorCode="NO_MONEY")
        self.assertEqual(await command.submit(send, quotes, "session"), dict(status="unknown"))
        error.ctidTraderAccountId = 42
        self.assertEqual(
            await command.submit(send, quotes, "session"),
            dict(status="rejected", reason="NO_MONEY"),
        )

    async def test_resting_prices_expiry_and_amendment_use_reviewed_row(self):
        now = time.time_ns() // 1_000_000
        quotes = Quotes()
        quotes.observe(
            api.ProtoOASpotEvent(
                ctidTraderAccountId=42, symbolId=7, bid=10100000, ask=10200000, timestamp=now
            ),
            "session",
        )
        sent = []
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        row = book.order.add(orderId=19, limitPrice=101.75)
        row.tradeData.symbolId, row.tradeData.tradeSide, row.tradeData.volume = 7, 1, 5

        async def send(request, **kwargs):
            if isinstance(request, api.ProtoOASymbolByIdReq):
                symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
                symbols.symbol.add(symbolId=7, digits=2, minVolume=5, maxVolume=100, stepVolume=5)
                return symbols
            if isinstance(request, api.ProtoOAReconcileReq):
                return book
            sent.append(request)
            event = api.ProtoOAExecutionEvent(ctidTraderAccountId=42, executionType=2)
            event.order.orderId = 19
            return event

        async def submit(**instruction):
            command = DemoOrder.model_validate(
                dict(
                    account_id="42",
                    instrument_id="7",
                    side="BUY",
                    quantity="0.05",
                    command_id=uuid4(),
                    boundary_ms=now,
                    resting=instruction,
                )
            )
            return await command.submit(send, quotes, "session")

        await submit(action="submit", kind="LIMIT", price="101.75", expiry=now + 60000)
        self.assertEqual((sent[-1].limitPrice, sent[-1].expirationTimestamp), (101.75, now + 60000))
        await submit(action="submit", kind="STOP", price="102.01")
        self.assertEqual(sent[-1].stopPrice, 102.01)
        with self.assertRaises(ValueError):
            await submit(action="submit", kind="STOP", price="102.001")
        await submit(action="update", kind="LIMIT", price="101.50", target="19", remaining="0.05")
        self.assertIsInstance(sent[-1], api.ProtoOAAmendOrderReq)
        self.assertEqual(sent[-1].limitPrice, 101.50)
        await submit(action="cancel", target="19", remaining="0.05")
        self.assertIsInstance(sent[-1], api.ProtoOACancelOrderReq)
        book.ClearField("order")
        with self.assertRaises(ValueError):
            await submit(
                action="update", kind="LIMIT", price="101.25", target="19", remaining="0.05"
            )
        position = book.position.add(positionId=31)
        position.tradeData.symbolId, position.tradeData.tradeSide, position.tradeData.volume = (
            7,
            1,
            5,
        )
        await submit(action="protect", target="31", remaining="0.05", stop="98.25")
        self.assertEqual((sent[-1].positionId, sent[-1].stopLoss), (31, 98.25))

    def test_native_target_binding_has_no_per_target_quantity(self):
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        for message in (
            api.ProtoOANewOrderReq(),
            api.ProtoOAAmendOrderReq(),
            api.ProtoOAAmendPositionSLTPReq(),
            book.order.add(),
            book.position.add(),
        ):
            with self.subTest(message=type(message).__name__):
                fields = message.DESCRIPTOR.fields
                targets = [
                    f for f in fields if "profit" in f.name.lower() or "tier" in f.name.lower()
                ]
                self.assertIn("takeProfit", {f.name for f in targets})
                for field in targets:
                    self.assertIn(field.name, {"takeProfit", "relativeTakeProfit"})
                    setattr(message, field.name, 105)
                    self.assertTrue(message.HasField(field.name))
                    self.assertEqual(getattr(message, field.name), 105)
