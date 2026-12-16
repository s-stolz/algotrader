import asyncio
import unittest
from importlib import import_module
from unittest.mock import Mock, patch

from app.infrastructure.ctrader_client import CtraderClient
from app.infrastructure.ctrader_protocol import CtraderProtocol
from app.infrastructure.manual_actions import Intervention
from ctrader_open_api import Protobuf
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from twisted.internet.defer import succeed
from twisted.internet.task import Clock
from twisted.internet.testing import StringTransport

common_messages = import_module("ctrader_open_api.messages.OpenApiCommonMessages_pb2")
ProtoHeartbeatEvent = getattr(common_messages, "ProtoHeartbeatEvent")
ProtoMessage = getattr(common_messages, "ProtoMessage")


class CtraderProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = Clock()
        self.patch = patch("app.infrastructure.ctrader_protocol.reactor", self.clock)
        self.patch.start()
        self.protocol = CtraderProtocol()
        self.protocol.factory = Mock()
        self.transport = StringTransport()
        self.protocol.makeConnection(self.transport)

    def tearDown(self):
        self.protocol.connectionLost(None)
        self.patch.stop()

    def test_missing_protocol_responses_aborts_transport(self):
        self.clock.advance(59)
        self.assertFalse(self.transport.disconnecting)
        self.clock.advance(1)
        self.assertTrue(self.transport.disconnecting)

    def test_heartbeats_keep_quiet_markets_connected(self):
        message = ProtoMessage(payloadType=ProtoHeartbeatEvent().payloadType).SerializeToString()
        for _ in range(10):
            self.clock.advance(20)
            self.protocol.stringReceived(message)
        self.assertFalse(self.transport.disconnecting)

    def test_disconnect_cancels_watchdog(self):
        self.protocol.connectionLost(None)
        self.clock.advance(120)
        self.assertFalse(self.transport.disconnecting)
        self.assertFalse(self.clock.getDelayedCalls())

    async def test_queued_cancel_is_bound_to_the_authorized_connection_until_wire_dispatch(self):
        broker = CtraderClient(Mock(account_id="42", host_type="demo", access_token="test"))
        broker._loop = asyncio.get_running_loop()
        broker._app_authenticated.set()
        client = broker._client
        self.enterContext(patch.object(client, "_runningReactor", self.clock))
        self.enterContext(
            patch.object(
                client, "whenConnected", side_effect=lambda **kwargs: succeed(self.protocol)
            )
        )
        self.protocol.factory.numberOfMessagesToSendPerSecond = 5
        command = Intervention.model_validate(
            dict(
                environment="demo",
                accountId="42",
                instrumentId="7",
                targetId="6",
                action="cancel",
                side="BUY",
                remaining="2.50",
                quantity=None,
                commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
            )
        )
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        order = book.order.add(orderId=6)
        order.tradeData.symbolId = 7
        order.tradeData.volume = 250
        order.tradeData.tradeSide = 1

        for before_write in (True, False):
            with self.subTest(before_write=before_write):
                self.transport.clear()
                broker._authorized_accounts.add(42)
                result = asyncio.create_task(broker.intervene(command, readback=False))
                await asyncio.sleep(0)
                self.protocol._sendStrings()
                reconcile = ProtoMessage.FromString(self.transport.value()[4:])
                self.assertIsInstance(Protobuf.extract(reconcile), api.ProtoOAReconcileReq)
                self.transport.clear()
                client._received(
                    ProtoMessage(
                        payloadType=book.payloadType,
                        payload=book.SerializePartialToString(),
                        clientMsgId=reconcile.clientMsgId,
                    )
                )
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                if not before_write:
                    self.protocol._sendStrings()
                    frame = ProtoMessage.FromString(self.transport.value()[4:])
                    self.assertEqual(frame.clientMsgId, str(command.command_id))
                    self.assertEqual(
                        Protobuf.extract(frame),
                        api.ProtoOACancelOrderReq(ctidTraderAccountId=42, orderId=6),
                    )
                event = api.ProtoOAAccountDisconnectEvent(ctidTraderAccountId=42)
                client._received(
                    ProtoMessage(payloadType=event.payloadType, payload=event.SerializeToString())
                )
                if before_write:
                    self.protocol._sendStrings()
                    self.assertEqual(self.transport.value(), b"")
                self.clock.advance(6)
                if before_write:
                    with self.assertRaisesRegex(ValueError, "not sent"):
                        await result
                else:
                    self.assertEqual(await result, {"status": "unknown"})

    async def test_only_intervening_changes_to_the_reviewed_row_prevent_dispatch(self):
        broker = CtraderClient(Mock(account_id="42", host_type="demo", access_token="test"))
        broker._loop = asyncio.get_running_loop()
        broker._app_authenticated.set()
        broker._authorized_accounts.add(42)
        client = broker._client
        self.enterContext(patch.object(client, "_runningReactor", self.clock))
        self.enterContext(
            patch.object(
                client, "whenConnected", side_effect=lambda **kwargs: succeed(self.protocol)
            )
        )
        self.protocol.factory.numberOfMessagesToSendPerSecond = 5
        symbols = api.ProtoOASymbolByIdRes(ctidTraderAccountId=42)
        symbols.symbol.add(symbolId=7, minVolume=10, stepVolume=5, maxVolume=500)
        book = api.ProtoOAReconcileRes(ctidTraderAccountId=42)
        position = book.position.add(positionId=6, positionStatus=1)
        order = book.order.add(orderId=6)
        for row in (position, order):
            row.tradeData.symbolId = 7
            row.tradeData.volume = 250
            row.tradeData.tradeSide = 1

        def receive(response, request_id=""):
            client._received(
                ProtoMessage(
                    payloadType=response.payloadType,
                    payload=response.SerializePartialToString(),
                    clientMsgId=request_id,
                )
            )

        for action, account, position_id, order_id, blocked in (
            ("close", 42, 6, 8, True),
            ("cancel", 42, 8, 6, True),
            ("close", 42, 8, 6, False),
            ("cancel", 42, 6, 8, False),
            ("close", 43, 6, 6, False),
        ):
            with self.subTest(action=action, account=account, position=position_id, order=order_id):
                command = Intervention.model_validate(
                    dict(
                        environment="demo",
                        accountId="42",
                        instrumentId="7",
                        targetId="6",
                        action=action,
                        side="BUY",
                        remaining="2.50",
                        quantity="1.25" if action == "close" else None,
                        commandId="c07962e3-1d9a-4586-be7c-dba86233102c",
                    )
                )
                self.transport.clear()
                task = asyncio.create_task(broker.intervene(command, readback=False))
                await asyncio.sleep(0)
                for response in ([symbols, book] if action == "close" else [book]):
                    self.protocol._sendStrings()
                    request = ProtoMessage.FromString(self.transport.value()[4:])
                    self.transport.clear()
                    receive(response, request.clientMsgId)
                    await asyncio.sleep(0)
                    await asyncio.sleep(0)

                fill = api.ProtoOAExecutionEvent(
                    ctidTraderAccountId=account, executionType="ORDER_FILLED"
                )
                fill.position.CopyFrom(position)
                fill.position.positionId = position_id
                fill.position.tradeData.volume = 130
                fill.order.orderId = order_id
                receive(fill)
                self.protocol._sendStrings()
                if blocked:
                    self.clock.advance(6)
                    self.assertEqual(self.transport.value(), b"")
                    with self.assertRaisesRegex(ValueError, "not sent"):
                        await task
                else:
                    frame = ProtoMessage.FromString(self.transport.value()[4:])
                    self.assertEqual(frame.clientMsgId, str(command.command_id))
                    fill.ctidTraderAccountId = 42
                    fill.position.positionId = 6
                    fill.order.orderId = 6
                    receive(fill, frame.clientMsgId)
                    self.assertEqual(await task, {"status": "pending", "orderId": "6"})
