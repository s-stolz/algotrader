from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.domain.value_objects import Timeframe
from app.infrastructure.account_events import AccountPublisher
from app.infrastructure.ctrader_client import CtraderClient
from app.settings import CtraderCredentials
from ctrader_open_api.messages import OpenApiMessages_pb2
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthRes,
    ProtoOAErrorRes,
    ProtoOASymbolsListRes,
)

ProtoOAApplicationAuthRes = getattr(OpenApiMessages_pb2, "ProtoOAApplicationAuthRes")


class CtraderClientAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        credentials = CtraderCredentials(
            client_id="id",
            secret="secret",
            host_type="demo",
            access_token="access",
            refresh_token="refresh",
            token_url="https://example.com/token",
            access_token_expires_in_seconds=2628000,
            token_request_timeout_seconds=10.0,
        )
        with patch.object(CtraderClient, "_create_client"):
            self.client = CtraderClient(credentials)

    async def test_stream_start_preserves_auth_failure_and_does_not_cache_success(self) -> None:
        send = AsyncMock(
            side_effect=[
                ProtoOAErrorRes(
                    errorCode="CH_ACCESS_TOKEN_INVALID", description="Access token is invalid"
                ),
                ProtoOAErrorRes(
                    errorCode="INVALID_REQUEST", description="Trading account is not authorized"
                ),
            ]
        )
        with patch.object(self.client, "_send_request", send):
            with self.assertRaisesRegex(RuntimeError, "CH_ACCESS_TOKEN_INVALID"):
                await self.client.register_trendbar_handler(
                    123, "BTCUSD", Timeframe.M1, AsyncMock()
                )
        self.assertNotIn(123, self.client._authorized_accounts)
        self.assertEqual(send.await_count, 1)

    async def test_failed_authorization_can_be_retried_and_success_is_cached(self) -> None:
        send = AsyncMock(
            side_effect=[
                ProtoOAErrorRes(errorCode="CH_ACCESS_TOKEN_INVALID"),
                ProtoOAAccountAuthRes(ctidTraderAccountId=123),
            ]
        )
        with patch.object(self.client, "_send_request", send):
            with self.assertRaisesRegex(RuntimeError, "CH_ACCESS_TOKEN_INVALID"):
                await self.client._authorize_account(123)
            await self.client._authorize_account(123)
            await self.client._authorize_account(123)
        self.assertEqual(send.await_count, 2)
        self.assertIn(123, self.client._authorized_accounts)

    async def test_unexpected_response_does_not_authorize_account(self) -> None:
        for response in (
            ProtoOAAccountAuthRes(ctidTraderAccountId=456),
            ProtoOASymbolsListRes(ctidTraderAccountId=123),
        ):
            with self.subTest(response=type(response).__name__):
                with patch.object(self.client, "_send_request", AsyncMock(return_value=response)):
                    with self.assertRaisesRegex(RuntimeError, "Unexpected.*authorization response"):
                        await self.client._authorize_account(123)
                self.assertNotIn(123, self.client._authorized_accounts)


class ValuationSubscriptionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.object(CtraderClient, "_create_client"):
            self.client = CtraderClient(Mock(account_id="42", host_type="demo"))
        self.redis = AsyncMock()
        publisher = AccountPublisher(self.redis, "demo", 42, 17)
        self.client.publishers[42] = publisher
        self.checkpoint = self.enterContext(
            patch.object(publisher, "checkpoint", side_effect=["1-0", "2-0", "3-0"])
        )
        self.subscribe = self.enterContext(patch.object(self.client, "_subscribe_spots"))
        self.unsubscribe = self.enterContext(patch.object(self.client, "_unsubscribe_spots"))

    async def assert_quote_delivered(self, symbol):
        self.redis.xadd.reset_mock()
        await self.client._emit_tick(
            OpenApiMessages_pb2.ProtoOASpotEvent(
                ctidTraderAccountId=42, symbolId=symbol, bid=120000, ask=125000, timestamp=123
            )
        )
        self.redis.xadd.assert_awaited_once()
        self.assertEqual(
            self.redis.xadd.await_args.args,
            (f"account-quotes:v1:demo:42:{symbol}", {"b": "1.2", "a": "1.25", "t": "123"}),
        )

    async def test_overlapping_snapshots_keep_new_exposure_and_conversion_quotes(self):
        observed = asyncio.Event()
        resume = asyncio.Event()
        routes = {"7": ["-9"]}

        async def read(*args):
            snapshot = {"valuation": {"routes": routes.copy()}}
            if not observed.is_set():
                observed.set()
                await resume.wait()
            return snapshot

        with patch("app.infrastructure.ctrader_client.read_snapshot", side_effect=read):
            joining = asyncio.create_task(self.client.configured_snapshot())
            await observed.wait()
            routes["8"] = ["-9"]
            recovery = asyncio.create_task(self.client.configured_snapshot())
            await asyncio.sleep(0)
            self.checkpoint.assert_awaited_once()
            resume.set()
            first, second = await asyncio.gather(joining, recovery)
            self.assertEqual((first["cursor"], second["cursor"]), ("1-0", "2-0"))
            self.assertCountEqual(
                [c.args for c in self.subscribe.await_args_list], [(42, 7), (42, 8), (42, 9)]
            )
            self.unsubscribe.assert_not_awaited()
            await self.assert_quote_delivered(8)
            del routes["7"]
            await self.client.configured_snapshot()
            self.unsubscribe.assert_awaited_once_with(42, 7)
            await self.assert_quote_delivered(9)

    async def test_reopened_exposure_reuses_chart_spots(self):
        exposed = {"valuation": {"routes": {"7": []}}}
        flat = {"valuation": {"routes": {}}}
        with (
            patch(
                "app.infrastructure.ctrader_client.read_snapshot",
                side_effect=[exposed, flat, exposed],
            ),
            patch.object(self.client, "_get_symbol", return_value=Mock(symbol_id=7)),
            patch.object(self.client, "_subscribe_live_trendbar"),
        ):
            await self.client.configured_snapshot()
            await self.client.register_trendbar_handler(42, "BTCUSD", Timeframe.M5, AsyncMock())
            await self.client.configured_snapshot()
            await self.client.configured_snapshot()
        self.unsubscribe.assert_not_awaited()
        self.subscribe.assert_awaited_once_with(42, 7)
        await self.assert_quote_delivered(7)

    async def test_reopened_exposure_recovers_after_unsubscribe_timeout(self):
        exposed = {"valuation": {"routes": {"7": []}}}
        flat = {"valuation": {"routes": {}}}
        self.unsubscribe.side_effect = TimeoutError
        with patch(
            "app.infrastructure.ctrader_client.read_snapshot", side_effect=[exposed, flat, exposed]
        ):
            await self.client.configured_snapshot()
            with self.assertRaises(TimeoutError):
                await self.client.configured_snapshot()
            await self.client.configured_snapshot()
        await self.assert_quote_delivered(7)
        self.assertEqual(self.subscribe.await_count, 2)


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch.object(CtraderClient, "_create_client", return_value=Mock()):
            self.client = CtraderClient(
                Mock(access_token="synthetic", client_id="test", secret="test")
            )
        self.client._loop = asyncio.get_running_loop()

    async def asyncTearDown(self):
        for task in (self.client._subscription_restore_task, self.client._application_auth_task):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_real_callbacks_restore_auth_spots_then_candles_after_brief_disconnect(self):
        self.client._app_authenticated.set()
        self.client._authorized_accounts.add(123)
        self.client._tick_handlers[(123, 1)] = {"tick": AsyncMock()}
        self.client._trendbar_handlers[(123, 1, "M1")] = {"bar": AsyncMock()}
        self.client._active_tick_streams.add((123, 1))
        self.client._active_trendbar_streams.add((123, 1, "M1"))
        requests = []

        async def respond(request):
            requests.append(type(request).__name__)
            return ProtoOAAccountAuthRes(ctidTraderAccountId=123)

        with patch.object(self.client, "_send_request", side_effect=respond):
            self.client._on_disconnected(self.client._client, "brief outage")
            self.client._on_message(self.client._client, ProtoOAApplicationAuthRes())
            for _ in range(20):
                await asyncio.sleep(0)
        self.assertEqual(
            requests,
            [
                "ProtoOAAccountAuthReq",
                "ProtoOASubscribeSpotsReq",
                "ProtoOASubscribeLiveTrendbarReq",
            ],
        )
        self.assertTrue(self.client.is_connected)

    async def test_token_invalidation_restores_only_the_affected_account_streams(self):
        from importlib import import_module

        common_messages = import_module("ctrader_open_api.messages.OpenApiCommonMessages_pb2")

        self.client._app_authenticated.set()
        for account in (123, 456):
            self.client._authorized_accounts.add(account)
            self.client._tick_handlers[(account, 1)] = {"tick": AsyncMock()}
            self.client._trendbar_handlers[(account, 1, "M1")] = {"bar": AsyncMock()}
            self.client._active_tick_streams.add((account, 1))
            self.client._active_trendbar_streams.add((account, 1, "M1"))

        invalidated = getattr(OpenApiMessages_pb2, "ProtoOAAccountsTokenInvalidatedEvent")(
            ctidTraderAccountIds=[123]
        )
        wrapped = getattr(common_messages, "ProtoMessage")(
            payloadType=invalidated.payloadType, payload=invalidated.SerializeToString()
        )
        requests = []

        async def respond(request):
            requests.append((type(request).__name__, request.ctidTraderAccountId))
            return ProtoOAAccountAuthRes(ctidTraderAccountId=request.ctidTraderAccountId)

        with patch.object(self.client, "_send_request", side_effect=respond):
            await self.client.access_token_refreshed()
            await self._finish_restoration()
            self.assertEqual(requests, [])
            self.client._on_message(self.client._client, wrapped)
            await self._finish_restoration()
        self.assertEqual(
            requests,
            [
                ("ProtoOAAccountAuthReq", 123),
                ("ProtoOASubscribeSpotsReq", 123),
                ("ProtoOASubscribeLiveTrendbarReq", 123),
            ],
        )
        self.assertTrue(self.client.is_connected)

    async def test_invalidation_during_authorization_discards_stale_receipt(self):
        from importlib import import_module

        common_messages = import_module("ctrader_open_api.messages.OpenApiCommonMessages_pb2")
        self.client._app_authenticated.set()
        account = 123
        self.client._access_token_provider = Mock(side_effect=["old", "replacement"])
        sent = asyncio.Event()
        first_response = asyncio.Event()
        tokens = []

        async def respond(request):
            tokens.append(request.accessToken)
            if len(tokens) == 1:
                sent.set()
                await first_response.wait()
            return ProtoOAAccountAuthRes(ctidTraderAccountId=account)

        with patch.object(self.client, "_send_request", side_effect=respond):
            auth = asyncio.create_task(self.client._authorize_account(account))
            await sent.wait()
            invalidated = getattr(OpenApiMessages_pb2, "ProtoOAAccountDisconnectEvent")(
                ctidTraderAccountId=account
            )
            wrap = getattr(common_messages, "ProtoMessage")
            self.client._on_message(
                self.client._client,
                wrap(payloadType=invalidated.payloadType, payload=invalidated.SerializeToString()),
            )
            first_response.set()
            with self.assertRaisesRegex(RuntimeError, "account session changed"):
                await auth
            await self.client.access_token_refreshed()
            self.assertNotIn(account, self.client._authorized_accounts)
            await self.client._authorize_account(account)
        self.assertEqual(tokens, ["old", "replacement"])

    async def test_rejected_subscription_retries_without_duplicate_successful_spots(self):
        self.client._app_authenticated.set()
        self.client._trendbar_handlers[(123, 1, "M1")] = {"bar": AsyncMock()}
        requests = []

        async def respond(request):
            name = type(request).__name__
            requests.append(name)
            if name == "ProtoOASubscribeLiveTrendbarReq" and requests.count(name) == 1:
                return ProtoOAErrorRes(errorCode="TEMPORARY")
            return ProtoOAAccountAuthRes(ctidTraderAccountId=123)

        with (
            patch.object(self.client, "_send_request", side_effect=respond),
            patch("app.infrastructure.ctrader_client.asyncio.sleep", AsyncMock()),
            self.assertLogs("app.infrastructure.ctrader_client", level="ERROR"),
        ):
            self.client._on_message(self.client._client, ProtoOAApplicationAuthRes())
            await self._finish_restoration()
        self.assertEqual(requests.count("ProtoOASubscribeSpotsReq"), 1)
        self.assertEqual(requests.count("ProtoOASubscribeLiveTrendbarReq"), 2)

    async def _finish_restoration(self):
        # Application-auth callback is delivered on the owning event loop.
        loop = asyncio.get_running_loop()
        delivered = loop.create_future()
        loop.call_soon(delivered.set_result, None)
        await delivered
        assert self.client._subscription_restore_task is not None
        await self.client._subscription_restore_task

    async def test_application_auth_rejection_retries_on_same_connection(self):
        from importlib import import_module

        common_messages = import_module("ctrader_open_api.messages.OpenApiCommonMessages_pb2")

        proto_message_type = getattr(common_messages, "ProtoMessage")
        from twisted.internet.defer import Deferred

        responses = [ProtoOAErrorRes(errorCode="TEMPORARY"), ProtoOAApplicationAuthRes()]
        requests = []
        delays = []
        original_sleep = asyncio.sleep

        def send(request):
            requests.append(type(request).__name__)
            response = responses.pop(0)
            wrapped = proto_message_type(
                payloadType=response.payloadType, payload=response.SerializeToString()
            )
            deferred = Deferred()
            asyncio.get_running_loop().call_soon(
                self.client._on_message, self.client._client, wrapped
            )
            asyncio.get_running_loop().call_soon(deferred.callback, wrapped)
            return deferred

        async def retry(delay):
            delays.append(delay)
            await original_sleep(0)

        with (
            patch.object(self.client._client, "send", side_effect=send),
            patch("app.infrastructure.ctrader_client.asyncio.sleep", retry),
            self.assertLogs("app.infrastructure.ctrader_client", level="ERROR"),
        ):
            self.client._on_connected(self.client._client)
            async with asyncio.timeout(1):
                while not self.client.is_connected:
                    await original_sleep(0)
                assert self.client._application_auth_task is not None
                await self.client._application_auth_task
        self.assertEqual(requests, ["ProtoOAApplicationAuthReq", "ProtoOAApplicationAuthReq"])
        self.assertEqual(delays, [1])

    async def test_failed_auth_does_not_cache_account(self):
        for response in (
            ProtoOAErrorRes(errorCode="DENIED"),
            ProtoOAAccountAuthRes(ctidTraderAccountId=456),
        ):
            with patch.object(self.client, "_send_request", AsyncMock(return_value=response)):
                with self.assertRaises(RuntimeError):
                    await self.client._authorize_account(123)
            self.assertNotIn(123, self.client._authorized_accounts)

    async def test_new_disconnect_cancels_restoration_and_clears_active_flags(self):
        self.client._app_authenticated.set()
        self.client._trendbar_handlers[(123, 1, "M1")] = {"bar": AsyncMock()}
        entered = asyncio.Event()

        async def stalled(_request):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(self.client, "_send_request", side_effect=stalled):
            self.client._on_message(self.client._client, ProtoOAApplicationAuthRes())
            await asyncio.wait_for(entered.wait(), 1)
            task = self.client._subscription_restore_task
            assert task is not None
            self.client._on_disconnected(self.client._client, "second outage")
            await asyncio.sleep(0)
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertFalse(self.client.is_connected)
        self.assertFalse(self.client._active_tick_streams)
        self.assertFalse(self.client._active_trendbar_streams)


if __name__ == "__main__":
    unittest.main()


class InstrumentBindingTests(unittest.IsolatedAsyncioTestCase):
    def client(self, resolved_id: int):
        from app.domain.models import Symbol
        from app.domain.value_objects import SymbolDescriptor, SymbolId

        credentials = CtraderCredentials(
            "id", "secret", "demo", "a", "r", "https://example.com", 120, 10
        )
        with patch.object(CtraderClient, "_create_client"):
            client = CtraderClient(credentials)
        client._authorized_accounts.add(123)
        cache = client._symbol_cache_for(123)
        cache.store_descriptor(SymbolDescriptor(SymbolId(1), "EURUSD", True))
        cache.store_full_symbol(Symbol(1, "EURUSD", 5, 4))
        current = ProtoOASymbolsListRes(ctidTraderAccountId=123)
        current.symbol.add(symbolId=resolved_id, symbolName="EURUSD", enabled=True)
        send = AsyncMock(return_value=current)
        spots = AsyncMock()
        trendbars = AsyncMock()
        history = AsyncMock(return_value=[])
        client._send_request = send
        client._subscribe_spots = spots
        client._subscribe_live_trendbar = trendbars
        client._fetch_trendbar_chunk = history
        return client, send, spots, trendbars, history

    async def test_name_remap_is_rejected_before_history_or_live_acquisition(self) -> None:
        from app.domain.instrument_binding import BrokerInstrumentMismatchError
        from app.domain.value_objects import AccountId

        for operation in ("history", "tick", "candle"):
            with self.subTest(operation=operation):
                client, send, spots, trendbars, history = self.client(resolved_id=2)
                with self.assertRaises(BrokerInstrumentMismatchError):
                    if operation == "history":
                        _ = [
                            bar
                            async for bar in client.stream_trendbars(
                                AccountId(123),
                                "EURUSD",
                                Timeframe.M1,
                                0,
                                59999,
                                None,
                                expected_symbol_id=1,
                            )
                        ]
                    elif operation == "tick":
                        await client.register_tick_handler(
                            123, "EURUSD", AsyncMock(), expected_symbol_id=1
                        )
                    else:
                        await client.register_trendbar_handler(
                            123, "EURUSD", Timeframe.M1, AsyncMock(), expected_symbol_id=1
                        )
                history.assert_not_awaited()
                spots.assert_not_awaited()
                trendbars.assert_not_awaited()
                self.assertEqual(
                    send.call_args.args[0].__class__.__name__,
                    "ProtoOASymbolsListReq",
                )

    async def test_matching_source_is_refreshed_then_acquired_by_expected_id(self) -> None:
        from app.domain.value_objects import AccountId

        client, send, _spots, _trendbars, history = self.client(resolved_id=1)
        bars = [
            bar
            async for bar in client.stream_trendbars(
                AccountId(123), "EURUSD", Timeframe.M1, 0, 59999, None, expected_symbol_id=1
            )
        ]
        self.assertEqual(bars, [])
        self.assertEqual(history.call_args.args[1], 1)
        self.assertEqual(send.await_count, 1)
