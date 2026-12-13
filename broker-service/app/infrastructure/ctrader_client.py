import asyncio
import logging
import threading
import time
import uuid
from collections import defaultdict
from functools import partial
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Mapping, Tuple, cast

from app.application.interfaces import BrokerPort, MarketDataPort, TrendbarHandler
from app.domain.instrument_binding import BrokerInstrumentMismatchError, verify_instrument_binding
from app.domain.models import Account, Deal, Order, Position, Symbol, Tick, Trendbar
from app.domain.value_objects import (
    AccountId,
    OrderId,
    PositionId,
    SymbolDescriptor,
    Timeframe,
)
from app.infrastructure.account_events import INTERRUPTED, AccountPublisher
from app.infrastructure.account_snapshot import (
    AccountAccessDeniedError,
    check_account_access,
    read_snapshot,
)
from app.infrastructure.ctrader_mappers import (
    map_deal,
    map_order,
    map_position,
    map_tick,
    map_trader,
    map_trendbar,
    resolve_timeframe,
)
from app.infrastructure.ctrader_protocol import CommandNotSentError, CtraderProtocol, QueuedCommand
from app.infrastructure.ctrader_symbol_cache import SymbolCache
from app.infrastructure.demo_orders import DemoOrder, Quotes, verified_route
from app.infrastructure.manual_actions import Intervention
from app.infrastructure.stream_registry import (
    TickSubscription,
    TrendbarSubscription,
)
from app.settings import CtraderCredentials
from ctrader_open_api import Client, Protobuf
from ctrader_open_api.endpoints import EndPoints
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq,
    ProtoOAAccountAuthRes,
    ProtoOAAccountDisconnectEvent,
    ProtoOAAccountLogoutReq,
    ProtoOAAccountsTokenInvalidatedEvent,
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOACancelOrderReq,
    ProtoOAClosePositionReq,
    ProtoOADealListReq,
    ProtoOADealListRes,
    ProtoOAErrorRes,
    ProtoOAExecutionEvent,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAGetAccountListByAccessTokenRes,
    ProtoOAGetTrendbarsReq,
    ProtoOAGetTrendbarsRes,
    ProtoOAMarginChangedEvent,
    ProtoOANewOrderReq,
    ProtoOAOrderListReq,
    ProtoOAOrderListRes,
    ProtoOAReconcileReq,
    ProtoOAReconcileRes,
    ProtoOASpotEvent,
    ProtoOASubscribeLiveTrendbarReq,
    ProtoOASubscribeSpotsReq,
    ProtoOASymbolChangedEvent,
    ProtoOATraderReq,
    ProtoOATraderRes,
    ProtoOATraderUpdatedEvent,
    ProtoOAUnsubscribeLiveTrendbarReq,
    ProtoOAUnsubscribeSpotsReq,
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOAClientPermissionScope,
    ProtoOAOrderType,
    ProtoOATimeInForce,
    ProtoOATradeSide,
    ProtoOATrendbarPeriod,
)
from google.protobuf.message import Message
from twisted.internet import reactor
from twisted.internet.defer import Deferred

logger = logging.getLogger(__name__)

TickHandler = Callable[[Tick], Awaitable[None]]

TRENDBAR_FETCH_CONCURRENCY = 2
TRENDBAR_RATE_LIMIT_RETRIES = 3
TRENDBAR_RETRY_BASE_DELAY_SECONDS = 0.25


def _timeframe_to_minutes(timeframe: Timeframe) -> int:
    """Convert timeframe to minutes for chunk size calculation."""
    mapping = {
        Timeframe.M1: 1,
        Timeframe.M2: 2,
        Timeframe.M3: 3,
        Timeframe.M4: 4,
        Timeframe.M5: 5,
        Timeframe.M10: 10,
        Timeframe.M15: 15,
        Timeframe.M30: 30,
        Timeframe.H1: 60,
        Timeframe.H4: 240,
        Timeframe.H12: 720,
        Timeframe.D1: 1440,
        Timeframe.W1: 10080,
        Timeframe.MN1: 43200,  # Approximate
    }
    return mapping.get(timeframe, 1)


class CtraderClient(BrokerPort, MarketDataPort):
    """Async wrapper that keeps Twisted reactor in a background thread."""

    def __init__(
        self,
        credentials: CtraderCredentials,
        request_timeout: float = 5.0,
        access_token_provider: Callable[[], str] | None = None,
    ) -> None:
        self._credentials = credentials
        self._valuation_subscriptions: dict[tuple[int, int], TickSubscription] = {}
        self._snapshot_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.publishers: dict[int, AccountPublisher] = {}
        self._account_tokens: dict[int, Callable[[], str]] = {}
        self._request_timeout = max(1.0, float(request_timeout))
        self._access_token_provider = access_token_provider or (
            lambda: self._credentials.access_token
        )

        # Twisted client setup
        self._client = self._create_client(credentials)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reactor_thread: threading.Thread | None = None

        # Authentication state
        self._app_authenticated = asyncio.Event()
        self._authorized_accounts: set[int] = set()

        # Shutdown state
        self._connection_session = "v1:" + uuid.uuid4().hex
        self._account_sessions: dict[int, str] = {}
        self._permission_versions: dict[int, int] = {}
        self.quotes = Quotes()
        self._reviewed_rows: dict[object, Intervention | DemoOrder] = {}
        self._restore_again = False
        self._shutting_down = False
        self._subscription_restore_task: asyncio.Task[None] | None = None
        self._application_auth_task: asyncio.Task[None] | None = None

        # Symbol cache
        self._symbol_caches: dict[int, SymbolCache] = {}

        # Tick streaming state
        self._tick_handlers: Dict[Tuple[int, int], Dict[str, TickHandler]] = {}
        self._tick_lock = asyncio.Lock()
        self._active_tick_streams: set[Tuple[int, int]] = set()

        # Trendbar streaming state (key: account_id, symbol_id, timeframe)
        self._trendbar_handlers: Dict[Tuple[int, int, str], Dict[str, TrendbarHandler]] = {}
        self._trendbar_lock = asyncio.Lock()
        self._active_trendbar_streams: set[Tuple[int, int, str]] = set()

        # Limit concurrent historical trendbar requests to reduce cTrader rate-limit bursts.
        self._trendbar_fetch_semaphore = asyncio.Semaphore(TRENDBAR_FETCH_CONCURRENCY)

    def _create_client(self, credentials: CtraderCredentials) -> Client:
        """Create and configure the Twisted client."""
        endpoint = (
            EndPoints.PROTOBUF_LIVE_HOST
            if credentials.host_type.lower() == "live"
            else EndPoints.PROTOBUF_DEMO_HOST
        )
        client = Client(endpoint, EndPoints.PROTOBUF_PORT, CtraderProtocol)
        client.setConnectedCallback(self._on_connected)
        client.setDisconnectedCallback(self._on_disconnected)
        client.setMessageReceivedCallback(self._on_message)
        return client

    # ------------------------------------------------------------- lifecycle

    def bind_account(self, account_id: int, token: Callable[[], str]) -> None:
        if str(account_id) == self._credentials.account_id:
            self._access_token_provider = token
        self._account_tokens[account_id] = token

    def _token(self, account_id: int) -> str:
        if self._account_tokens:
            return self._account_tokens[account_id]()
        return self._access_token_provider()

    async def connect(self, *peers: "CtraderClient") -> None:
        if self._reactor_thread:
            return
        for host in (self, *peers):
            host._loop = asyncio.get_running_loop()
        self._reactor_thread = threading.Thread(
            target=self._start_reactor, args=(peers,), daemon=True
        )
        self._reactor_thread.start()
        await asyncio.gather(*(host._app_authenticated.wait() for host in (self, *peers)))

    async def disconnect(self) -> None:
        self._shutting_down = True
        for publisher in self.publishers.values():
            await publisher.close()
        if self._application_auth_task is not None:
            self._application_auth_task.cancel()
            await asyncio.gather(self._application_auth_task, return_exceptions=True)
        if self._subscription_restore_task is not None:
            self._subscription_restore_task.cancel()
            await asyncio.gather(self._subscription_restore_task, return_exceptions=True)
        for account_id in list(self._authorized_accounts) if self.is_connected else ():
            try:
                await self._send_request(ProtoOAAccountLogoutReq(ctidTraderAccountId=account_id))
            except Exception:
                logger.exception("Failed to logout account %s", account_id)
        if self._reactor_thread and reactor.running:  # type: ignore[attr-defined]
            reactor.callFromThread(reactor.stop)  # type: ignore[attr-defined]
        if self._reactor_thread:
            self._reactor_thread.join(timeout=2)
            self._reactor_thread = None

    @property
    def is_connected(self) -> bool:
        return self._app_authenticated.is_set()

    async def access_token_refreshed(self) -> None:
        # The server event identifies which sessions were dropped. It can arrive
        # before or after OAuth returns; a restore always reads the current token.
        self._request_subscription_restoration()

    # ------------------------------------------------------------- BrokerPort

    def trading_session(self, account_id: int) -> Callable[[], bool]:
        session = self._transport_session(account_id)
        permissions = self._permission_versions.get(account_id)
        try:
            token = self._token(account_id)
        except (KeyError, RuntimeError) as exc:
            raise CommandNotSentError() from exc

        def current() -> bool:
            try:
                return (
                    self.is_connected
                    and not self._shutting_down
                    and account_id in self._authorized_accounts
                    and session == self._transport_session(account_id)
                    and permissions == self._permission_versions.get(account_id)
                    and token == self._token(account_id)
                )
            except (KeyError, RuntimeError):
                return False

        return current

    def _demo_instrument_available(self, command: DemoOrder) -> bool:
        cache = self._symbol_cache_for(int(command.account_id))
        descriptor = cache.get_by_id(int(command.instrument_id))
        return (
            self._credentials.host_type == command.environment
            and verified_route(
                command.environment, command.account_id, command.instrument_id, command.symbol
            )
            and descriptor is not None
            and descriptor.symbol_name == command.symbol
            and descriptor.enabled is True
            and cache.get_by_name(command.symbol) == descriptor
        )

    def _review_current(self, review: object | None) -> bool:
        if review is None:
            return False
        action = self._reviewed_rows.get(review)
        if isinstance(action, DemoOrder):
            return self._demo_instrument_available(action)
        return action is not None

    async def demo_order(self, command: DemoOrder, eligible: Callable[[], bool], check: bool):
        account = int(command.account_id)
        if not self._demo_instrument_available(command):
            raise ValueError("Bot instrument unavailable")
        session = self._transport_session(account)
        review = object()
        self._reviewed_rows[review] = command
        try:
            send = partial(self._send_request, eligible=eligible, review=review)
            if check:
                if command.sizing_check:
                    result = await command.sizing(send, self.quotes, session)
                else:
                    digits = await command.verify(send, self.quotes, session)
                    result = dict(tick_size=format(10**-digits, f".{digits}f"))
                if not self._review_current(review) or not eligible():
                    raise CommandNotSentError()
                return result
            return await command.submit(send, self.quotes, session)
        finally:
            self._reviewed_rows.pop(review, None)

    async def intervene(
        self, action: Intervention, readback: bool, *, eligible: Callable[[], bool] | None = None
    ) -> dict:
        if self._credentials.host_type != action.environment:
            raise ValueError("Account environment changed")
        if readback:
            return await action.readback(self._send_request)
        current = eligible or self.trading_session(int(action.account_id))
        review = object()
        self._reviewed_rows[review] = action
        try:
            send = partial(self._send_request, eligible=current, review=review)
            return await action.submit(send)
        finally:
            self._reviewed_rows.pop(review, None)

    async def configured_snapshot(self, history_from: int | None = None) -> dict[str, Any]:
        account = self._credentials.account_id
        if not account.isdecimal():
            raise PermissionError("No account configured")
        return await self.account_snapshot(int(account), history_from)

    async def account_snapshot(self, account_id: int, history_from: int | None) -> dict[str, Any]:
        # Keep checkpoint, exposure read and quote subscriptions in the same order.
        async with self._snapshot_locks[account_id]:
            try:
                return await self._account_snapshot(account_id, history_from)
            except AccountAccessDeniedError as exc:
                raise PermissionError("Account unauthorized") from exc

    async def _account_snapshot(self, account_id: int, history_from: int | None) -> dict[str, Any]:
        publisher = self.publishers.get(account_id)
        cursor = await publisher.checkpoint() if publisher else None
        snapshot = await read_snapshot(
            account_id,
            self._credentials.host_type,
            self._token(account_id),
            self._send_request,
            self._authorize_account,
            self._symbol_cache_for(account_id),
            history_from,
        )
        if publisher:
            snapshot["valuation"]["quoteFrom"] = publisher.quote_from
            await self._follow_exposure(account_id, publisher, snapshot["valuation"]["routes"])
            snapshot.update(
                cursor=cursor,
                session=publisher.session,
                symbols={
                    str(d.symbol_id): d.symbol_name
                    for d in self._symbol_cache_for(account_id).get_all_descriptors()
                },
            )
        return snapshot

    async def list_accounts(self, selected: int | None = None) -> list[Account]:
        token = self._token(selected) if selected is not None else self._access_token_provider()
        res = cast(
            ProtoOAGetAccountListByAccessTokenRes,
            await self._send_request(ProtoOAGetAccountListByAccessTokenReq(accessToken=token)),
        )
        accounts: list[Account] = []
        is_live_host = self._credentials.host_type == "live"
        for entry in res.ctidTraderAccount:
            if selected is not None and selected != entry.ctidTraderAccountId:
                continue
            if entry.isLive != is_live_host:
                continue

            try:
                trader = await self._get_trader(entry.ctidTraderAccountId)
                if trader.ctidTraderAccountId != entry.ctidTraderAccountId:
                    raise RuntimeError("Broker returned a different trader")
                accounts.append(
                    map_trader(
                        trader,
                        is_live=entry.isLive,
                        permission_scope=ProtoOAClientPermissionScope.Name(res.permissionScope),
                    )
                )
            except Exception:
                if selected is not None:
                    raise
                logger.warning("Skipped unavailable account %s", entry.ctidTraderAccountId)
        return accounts

    async def get_open_orders(self, account_id: AccountId) -> list[Order]:
        data = await self._reconcile(account_id)
        return [
            map_order(order, self._symbol_cache_for(int(account_id)).get_by_id)
            for order in data.order
        ]

    async def get_order_history(
        self,
        account_id: AccountId,
        from_ts: int | None = None,
        to_ts: int | None = None,
    ) -> list[Order]:
        await self._authorize_account(int(account_id))

        req = ProtoOAOrderListReq(
            ctidTraderAccountId=int(account_id),
            fromTimestamp=from_ts or 0,
            toTimestamp=to_ts or 2147483646000,
        )

        res = await self._send_request(req)

        if isinstance(res, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, res)
            raise RuntimeError(
                f"cTrader API error (code {error_res.errorCode}): {error_res.description}"
            )

        res = cast(ProtoOAOrderListRes, res)
        return [
            map_order(order, self._symbol_cache_for(int(account_id)).get_by_id)
            for order in res.order
        ]

    async def place_order(
        self,
        account_id: AccountId,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        symbol = payload["symbol"].upper()
        account_id_int = int(account_id)
        info = await self._get_symbol(account_id_int, symbol)
        req = ProtoOANewOrderReq(ctidTraderAccountId=account_id_int)
        req.symbolId = info.symbol_id
        req.orderType = ProtoOAOrderType.Value(payload["orderType"])
        req.tradeSide = ProtoOATradeSide.Value(payload["tradeSide"])
        req.volume = payload["volume"]
        if "limitPrice" in payload:
            req.limitPrice = payload["limitPrice"]
        if "stopPrice" in payload:
            req.stopPrice = payload["stopPrice"]
        if "stopLoss" in payload:
            req.stopLoss = payload["stopLoss"]
        if "takeProfit" in payload:
            req.takeProfit = payload["takeProfit"]
        if "timeInForce" in payload:
            req.timeInForce = ProtoOATimeInForce.Value(payload["timeInForce"])
        if "expirationTimestamp" in payload:
            req.expirationTimestamp = payload["expirationTimestamp"]
        if payload.get("comment"):
            req.comment = payload["comment"]
        if payload.get("label"):
            req.label = payload["label"]
        if payload.get("clientOrderId"):
            req.clientOrderId = payload["clientOrderId"]
        await self._send_request(req)

        return {
            "status": "submitted",
            "symbol": symbol,
            "volume": req.volume,
        }

    async def cancel_order(self, account_id: AccountId, order_id: OrderId) -> None:
        req = ProtoOACancelOrderReq(
            ctidTraderAccountId=int(account_id),
            orderId=int(order_id),
        )
        await self._send_request(req)

    async def get_open_positions(self, account_id: AccountId) -> list[Position]:
        data = await self._reconcile(account_id)
        return [
            map_position(pos, self._symbol_cache_for(int(account_id)).get_by_id)
            for pos in data.position
        ]

    async def get_deal_history(
        self,
        account_id: AccountId,
        from_ts: int | None = None,
        to_ts: int | None = None,
    ) -> list[Deal]:
        await self._authorize_account(int(account_id))

        req = ProtoOADealListReq(
            ctidTraderAccountId=int(account_id),
            fromTimestamp=from_ts or 0,
            toTimestamp=to_ts or 2147483646000,
        )

        res = await self._send_request(req)

        if isinstance(res, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, res)
            raise RuntimeError(
                f"cTrader API error (code {error_res.errorCode}): {error_res.description}"
            )

        res = cast(ProtoOADealListRes, res)
        return [
            map_deal(deal, self._symbol_cache_for(int(account_id)).get_by_id) for deal in res.deal
        ]

    async def close_position(
        self,
        account_id: AccountId,
        position_id: PositionId,
        close_volume: int | None = None,
    ) -> dict[str, Any]:
        req = ProtoOAClosePositionReq(
            ctidTraderAccountId=int(account_id), positionId=int(position_id)
        )
        if close_volume:
            req.volume = int(close_volume)
        await self._send_request(req)

        return {
            "status": "close-requested",
            "positionId": int(position_id),
        }

    # ---------------------------------------------------------- MarketDataPort

    async def _fetch_trendbar_chunk(
        self,
        account_id: int,
        symbol_id: int,
        digits: int,
        timeframe: Timeframe,
        from_ts: int,
        to_ts: int | None,
        limit: int | None,
    ) -> list[Trendbar]:
        """Fetch a single chunk of trendbars from the cTrader API."""
        attempt = 0
        while True:
            attempt += 1
            async with self._trendbar_fetch_semaphore:
                req = ProtoOAGetTrendbarsReq(
                    ctidTraderAccountId=account_id,
                    symbolId=symbol_id,
                    period=ProtoOATrendbarPeriod.Value(timeframe.value),
                    fromTimestamp=from_ts,
                )
                if to_ts is not None:
                    req.toTimestamp = to_ts
                if limit:
                    req.count = limit

                res = await self._send_request(req)

            if isinstance(res, ProtoOAGetTrendbarsRes):
                res = cast(ProtoOAGetTrendbarsRes, res)
                if not res.IsInitialized():
                    raise RuntimeError("Incomplete cTrader historical response")
                if not res.trendbar and getattr(res, "hasMore", False):
                    raise RuntimeError("cTrader reports more history without a pagination cursor")
                return [map_trendbar(tb, digits=digits) for tb in res.trendbar]
            if not isinstance(res, ProtoOAErrorRes):
                raise RuntimeError("Unexpected cTrader historical response")

            error_res = cast(ProtoOAErrorRes, res)
            if not self._is_rate_limit_error(error_res.description):
                raise RuntimeError(
                    f"cTrader API error (code {error_res.errorCode}): {error_res.description}"
                )

            if attempt > TRENDBAR_RATE_LIMIT_RETRIES:
                raise RuntimeError(
                    "cTrader API rate limit exceeded for trendbar requests after retries: "
                    f"{error_res.description}"
                )

            delay_seconds = TRENDBAR_RETRY_BASE_DELAY_SECONDS * attempt
            logger.warning(
                "Rate limited while fetching trendbars "
                "(attempt=%s/%s, delay=%.2fs, symbol_id=%s, timeframe=%s)",
                attempt,
                TRENDBAR_RATE_LIMIT_RETRIES,
                delay_seconds,
                symbol_id,
                timeframe.value,
            )
            await asyncio.sleep(delay_seconds)

    async def stream_trendbars(  # noqa: C901
        self,
        account_id: AccountId,
        symbol: str,
        timeframe: Timeframe,
        from_ts: int,
        to_ts: int | None,
        limit: int | None,
        expected_symbol_id: int | None = None,
    ) -> AsyncIterator[Trendbar]:
        """Exhaust finite windows, paging backwards as cTrader's count requires."""
        info = await self._get_symbol(int(account_id), symbol.upper(), expected_symbol_id)
        final_to = to_ts if to_ts is not None else int(time.time() * 1000)
        window_span = 10000 * _timeframe_to_minutes(timeframe) * 60 * 1000
        current_from = from_ts
        total_yielded = 0

        while current_from <= final_to:
            window_to = min(current_from + window_span - 1, final_to)
            page_to = window_to
            window_bars: list[Trendbar] = []
            while page_to >= current_from:
                page = await self._fetch_trendbar_chunk(
                    int(account_id),
                    info.symbol_id,
                    info.digits,
                    timeframe,
                    current_from,
                    page_to,
                    10000,
                )
                if not page:
                    break
                timestamps = [bar.t for bar in page]
                if len(set(timestamps)) != len(timestamps) or max(timestamps) > page_to:
                    raise RuntimeError(
                        "cTrader historical pagination did not advance within interval"
                    )
                # Keep only this window; older count-based bars prove its lower bound.
                window_bars.extend(bar for bar in page if bar.t >= current_from)
                # Even a short page can be provider-limited. Query the earlier remainder.
                page_to = min(timestamps) - 1

            for bar in sorted(window_bars, key=lambda item: item.t):
                yield bar
                total_yielded += 1
                if limit is not None and total_yielded >= limit:
                    return
            current_from = window_to + 1

    async def list_symbols(
        self,
        account_id: AccountId,
        *,
        refresh: bool = False,
    ) -> list[SymbolDescriptor]:
        cache = self._symbol_cache_for(int(account_id))
        await cache.ensure_populated(
            int(account_id),
            self._authorize_account,
            self._send_request,
            force_refresh=refresh,
        )

        return cache.get_all_descriptors()

    async def get_symbol(self, account_id: AccountId, symbol: str) -> Symbol:
        symbol_data = await self._get_symbol(int(account_id), symbol.upper())
        return await self._symbol_cache_for(int(account_id)).enrich_metadata(
            int(account_id), symbol_data, self._send_request
        )

    # ---------------------------------------------------------- tick streaming

    async def _follow_exposure(
        self, account: int, publisher: AccountPublisher, routes: dict[str, list[str]]
    ) -> None:
        required = {(account, int(symbol)) for symbol in routes}
        required.update((account, abs(int(leg))) for legs in routes.values() for leg in legs)
        for key, subscription in list(self._valuation_subscriptions.items()):
            if key[0] == account and key not in required:
                await self.unregister_tick_handler(subscription)
        async with self._tick_lock:
            for key in required:
                if key not in self._active_tick_streams:
                    await self._subscribe_spots(*key)
                    self._active_tick_streams.add(key)
                if key not in self._valuation_subscriptions:
                    token = str(uuid.uuid4())
                    subscription = TickSubscription(account, str(key[1]), key[1], token)
                    self._valuation_subscriptions[key] = subscription
                    self._tick_handlers.setdefault(key, {})[token] = publisher.handler(key[1])

    async def register_tick_handler(
        self,
        account_id: int,
        symbol: str,
        handler: TickHandler,
        expected_symbol_id: int | None = None,
    ) -> TickSubscription:
        full_info = await self._get_symbol(account_id, symbol.upper(), expected_symbol_id)

        key = (account_id, full_info.symbol_id)
        token = str(uuid.uuid4())
        async with self._tick_lock:
            if key not in self._active_tick_streams:
                await self._subscribe_spots(account_id, full_info.symbol_id)
                self._active_tick_streams.add(key)
            self._tick_handlers.setdefault(key, {})[token] = handler

        return TickSubscription(
            account_id=account_id,
            symbol=full_info.symbol_name,
            symbol_id=full_info.symbol_id,
            token=token,
        )

    async def unregister_tick_handler(self, subscription: TickSubscription) -> None:
        """Unregister a tick handler."""
        key = (subscription.account_id, subscription.symbol_id)
        async with self._trendbar_lock, self._tick_lock:
            handlers = self._tick_handlers.get(key)
            if not handlers:
                return

            handlers.pop(subscription.token, None)
            if self._valuation_subscriptions.get(key) == subscription:
                del self._valuation_subscriptions[key]

            if not handlers:
                self._tick_handlers.pop(key, None)

                if key in self._active_tick_streams:
                    has_trendbar_subscriptions = False
                    for acc_id, sym_id, _ in self._trendbar_handlers.keys():
                        if acc_id == subscription.account_id and sym_id == subscription.symbol_id:
                            has_trendbar_subscriptions = True
                            break

                    if not has_trendbar_subscriptions:
                        # A timeout leaves the upstream state unknown. Require a new subscription.
                        self._active_tick_streams.remove(key)
                        await self._unsubscribe_spots(
                            subscription.account_id, subscription.symbol_id
                        )

    # ------------------------------------------------------ trendbar streaming

    async def register_trendbar_handler(
        self,
        account_id: int,
        symbol: str,
        timeframe: Timeframe,
        handler: TrendbarHandler,
        expected_symbol_id: int | None = None,
    ) -> TrendbarSubscription:
        full_info = await self._get_symbol(account_id, symbol.upper(), expected_symbol_id)

        key = (account_id, full_info.symbol_id, timeframe.value)
        token = str(uuid.uuid4())

        async with self._trendbar_lock:
            handlers = self._trendbar_handlers.setdefault(key, {})
            handlers[token] = handler

            try:
                if key not in self._active_trendbar_streams:
                    spot_key = (account_id, full_info.symbol_id)
                    async with self._tick_lock:
                        if spot_key not in self._active_tick_streams:
                            await self._subscribe_spots(account_id, full_info.symbol_id)
                            self._active_tick_streams.add(spot_key)

                    await self._subscribe_live_trendbar(account_id, full_info.symbol_id, timeframe)
                    self._active_trendbar_streams.add(key)
            except BaseException:
                handlers.pop(token, None)
                if not handlers:
                    self._trendbar_handlers.pop(key, None)
                raise

        return TrendbarSubscription(
            account_id=account_id,
            symbol=full_info.symbol_name,
            symbol_id=full_info.symbol_id,
            timeframe=timeframe,
            token=token,
        )

    async def unregister_trendbar_handler(self, subscription: "TrendbarSubscription") -> None:
        key = (subscription.account_id, subscription.symbol_id, subscription.timeframe.value)

        async with self._trendbar_lock:
            handlers = self._trendbar_handlers.get(key)
            if not handlers:
                return

            handlers.pop(subscription.token, None)
            if not handlers:
                self._trendbar_handlers.pop(key, None)
                if key in self._active_trendbar_streams:
                    await self._unsubscribe_live_trendbar(
                        subscription.account_id,
                        subscription.symbol_id,
                        subscription.timeframe,
                    )
                    self._active_trendbar_streams.remove(key)

    # --------------------------------------------------------------- internals

    def _start_reactor(self, peers: tuple["CtraderClient", ...]) -> None:
        try:
            for host in (self, *peers):
                host._client.startService()
            reactor.run(installSignalHandlers=0)  # type: ignore[attr-defined]
        except Exception:
            logger.exception(
                "Twisted reactor crashed while running cTrader client service "
                "(shutting_down=%s, thread=%s, reactor_running=%s)",
                getattr(self, "_shutting_down", None),
                threading.current_thread().name,
                getattr(reactor, "running", None),
            )

    def _on_connected(self, client: Client) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._start_application_authentication)

    def _start_application_authentication(self) -> None:
        if self._shutting_down:
            return
        if self._application_auth_task is not None:
            self._application_auth_task.cancel()
        self._application_auth_task = asyncio.create_task(self._authenticate_application())

    async def _authenticate_application(self) -> None:
        delay = 1
        while not self._shutting_down:
            try:
                req = ProtoOAApplicationAuthReq(
                    clientId=self._credentials.client_id,
                    clientSecret=self._credentials.secret,
                )
                response = await self._await_deferred(self._client.send(req))
                if not isinstance(Protobuf.extract(response), ProtoOAApplicationAuthRes):
                    raise RuntimeError("cTrader application authorization failed")
                return
            except Exception:
                logger.error("Failed cTrader application authentication; retry=%s", delay)
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)

    def _on_disconnected(self, client: Client, reason: str) -> None:
        # Twisted serializes transport callbacks. Capture identity there, before
        # dispatching event coroutines, so queued old events cannot inherit it.
        self._connection_session = "v1:" + uuid.uuid4().hex
        self._account_sessions.clear()
        if self._shutting_down:
            logger.info("Disconnected from cTrader (graceful shutdown)")
        else:
            logger.warning("Disconnected from cTrader: %s", reason)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._connection_lost)

    def _connection_lost(self) -> None:
        self._app_authenticated.clear()
        if self._application_auth_task is not None:
            self._application_auth_task.cancel()
        for publisher in self.publishers.values():
            publisher.enqueue(INTERRUPTED)
        self._authorized_accounts.clear()
        self._active_tick_streams.clear()
        self._active_trendbar_streams.clear()
        if self._subscription_restore_task is not None:
            self._subscription_restore_task.cancel()

    def _application_authenticated(self) -> None:
        self._app_authenticated.set()
        self._request_subscription_restoration()

    def _request_subscription_restoration(self) -> None:
        if self._shutting_down or not self.is_connected:
            return
        task = self._subscription_restore_task
        if task and not task.done() and not task.cancelling():
            self._restore_again = True
            return
        self._subscription_restore_task = asyncio.create_task(self._restore_subscriptions())

    async def _restore_subscriptions(self) -> None:
        delay = 1
        while not self._shutting_down and self.is_connected:
            self._restore_again = False
            unfinished = False
            # Registration and restoration share one lock order. Retain handlers
            # but acknowledge active subscriptions only after upstream success.
            async with self._trendbar_lock, self._tick_lock:
                spot_keys = set(self._tick_handlers) | {
                    (account_id, symbol_id) for account_id, symbol_id, _ in self._trendbar_handlers
                }
                for account_id, symbol_id in sorted(spot_keys - self._active_tick_streams):
                    try:
                        await self._authorize_account(account_id)
                        await self._subscribe_spots(account_id, symbol_id)
                        self._active_tick_streams.add((account_id, symbol_id))
                    except Exception:
                        unfinished = True
                        logger.exception(
                            "Failed to restore cTrader spots; account=%s symbol_id=%s retry=%s",
                            account_id,
                            symbol_id,
                            delay,
                        )
                for key in list(self._trendbar_handlers):
                    if key not in self._active_trendbar_streams:
                        account_id, symbol_id, timeframe = key
                        # A failed spot subscription blocks only its own trendbars.
                        if (account_id, symbol_id) not in self._active_tick_streams:
                            continue
                        try:
                            await self._subscribe_live_trendbar(
                                account_id, symbol_id, Timeframe(timeframe)
                            )
                            self._active_trendbar_streams.add(key)
                        except Exception:
                            unfinished = True
                            logger.exception(
                                "Failed to restore cTrader trendbars; account=%s symbol_id=%s "
                                "timeframe=%s retry=%s",
                                account_id,
                                symbol_id,
                                timeframe,
                                delay,
                            )
            if self._restore_again:
                continue
            if not unfinished:
                return
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    def _transport_session(self, account_id: int) -> str:
        return self._account_sessions.get(account_id, self._connection_session)

    def _invalidate_account_subscriptions(self, accounts: set[int]) -> None:
        for account in accounts:
            if account in self.publishers:
                self.publishers[account].enqueue(INTERRUPTED)
        self._authorized_accounts.difference_update(accounts)
        self._active_tick_streams = {k for k in self._active_tick_streams if k[0] not in accounts}
        self._active_trendbar_streams = {
            k for k in self._active_trendbar_streams if k[0] not in accounts
        }
        self._request_subscription_restoration()

    def _observe_eligibility(
        self, event: ProtoOAExecutionEvent | ProtoOATraderUpdatedEvent | ProtoOAMarginChangedEvent
    ):
        if isinstance(event, ProtoOAExecutionEvent):
            # Snapshot active reviews because asyncio starts and finishes them off the reactor.
            for review, action in self._reviewed_rows.copy().items():
                if action.references_row_in(event):
                    self._reviewed_rows.pop(review, None)
        elif isinstance(event, ProtoOATraderUpdatedEvent) and (
            event.trader.HasField("accessRights") or event.trader.HasField("accountType")
        ):
            account = event.ctidTraderAccountId
            self._permission_versions[account] = self._permission_versions.get(account, 0) + 1

    def _invalidate_symbol_reviews(self, change: ProtoOASymbolChangedEvent) -> None:
        for review, action in self._reviewed_rows.copy().items():
            if (
                isinstance(action, DemoOrder)
                and int(action.account_id) == change.ctidTraderAccountId
                and int(action.instrument_id) in change.symbolId
            ):
                self._reviewed_rows.pop(review, None)

    def _on_message(self, client: Client, message) -> None:
        if self._loop is None:
            return

        payload_type = message.payloadType
        if payload_type == ProtoOAApplicationAuthRes().payloadType:
            self._loop.call_soon_threadsafe(self._application_authenticated)
            return

        if payload_type in (
            ProtoOAAccountsTokenInvalidatedEvent().payloadType,
            ProtoOAAccountDisconnectEvent().payloadType,
        ):
            proto = Protobuf.extract(message)
            if isinstance(proto, ProtoOAAccountsTokenInvalidatedEvent):
                accounts = set(proto.ctidTraderAccountIds)
            else:
                accounts = {cast(ProtoOAAccountDisconnectEvent, proto).ctidTraderAccountId}
            for account in accounts:
                self._account_sessions[account] = "v1:" + uuid.uuid4().hex
            self._loop.call_soon_threadsafe(self._invalidate_account_subscriptions, accounts)
            return

        if payload_type in (
            ProtoOAExecutionEvent().payloadType,
            ProtoOATraderUpdatedEvent().payloadType,
            ProtoOAMarginChangedEvent().payloadType,
        ):
            fact = cast(
                ProtoOAExecutionEvent | ProtoOATraderUpdatedEvent | ProtoOAMarginChangedEvent,
                Protobuf.extract(message),
            )
            account = fact.ctidTraderAccountId
            self._observe_eligibility(fact)
            if publisher := self.publishers.get(account):
                self._loop.call_soon_threadsafe(
                    publisher.receive, fact, self._symbol_cache_for(account)
                )
            return

        if payload_type == ProtoOASymbolChangedEvent().payloadType:
            self._invalidate_symbol_reviews(
                cast(ProtoOASymbolChangedEvent, Protobuf.extract(message))
            )
            return

        if payload_type == ProtoOASpotEvent().payloadType:
            self._receive_spot(cast(ProtoOASpotEvent, Protobuf.extract(message)), self._loop)

    def _receive_spot(self, event: ProtoOASpotEvent, loop: asyncio.AbstractEventLoop) -> None:
        session = self._transport_session(event.ctidTraderAccountId)
        # The reactor can drain queued orders before asyncio delivers the tick.
        self.quotes.observe(event, session)
        asyncio.run_coroutine_threadsafe(self._emit_tick(event, session), loop)
        if event.trendbar:
            asyncio.run_coroutine_threadsafe(self._emit_trendbars(event, session), loop)

    async def _emit_tick(
        self, event: ProtoOASpotEvent, transport_session: str | None = None
    ) -> None:
        """Emit tick events to registered handlers."""
        key = (event.ctidTraderAccountId, event.symbolId)
        transport_session = transport_session or self._transport_session(key[0])
        async with self._tick_lock:
            if transport_session != self._transport_session(key[0]):
                return
            handlers = list(self._tick_handlers.get(key, {}).values())
        if not handlers:
            return

        info = self._symbol_cache_for(event.ctidTraderAccountId).get_full_by_id(event.symbolId)
        if not info and key not in self._valuation_subscriptions:
            logger.warning("No symbol info for symbol_id=%s", event.symbolId)
            return

        tick = map_tick(event.bid, event.ask, event.timestamp, info.digits if info else 5)
        if len(handlers) == 1:
            try:
                await handlers[0](tick)
            except Exception:
                logger.exception("Tick handler failed for account=%s symbol_id=%s", *key)
            return

        await asyncio.gather(*(handler(tick) for handler in handlers), return_exceptions=True)

    async def _emit_trendbars(
        self, event: ProtoOASpotEvent, transport_session: str | None = None
    ) -> None:
        """Emit live trendbars from a spot event to registered handlers."""
        transport_session = transport_session or self._transport_session(event.ctidTraderAccountId)
        if transport_session != self._transport_session(event.ctidTraderAccountId):
            return
        info = self._symbol_cache_for(event.ctidTraderAccountId).get_full_by_id(event.symbolId)
        if not info:
            logger.warning("No symbol info for trendbar symbol_id=%s", event.symbolId)
            return

        # Get the bid price from the spot event as close price for live bars.
        bid_price: int | None = event.bid if event.bid else None

        for proto_bar in event.trendbar:
            try:
                timeframe = resolve_timeframe(proto_bar.period)
            except ValueError:
                logger.warning("Unknown trendbar period: %s", proto_bar.period)
                continue

            key = (event.ctidTraderAccountId, event.symbolId, timeframe.value)
            async with self._trendbar_lock:
                handlers = list(self._trendbar_handlers.get(key, {}).values())

            if transport_session != self._transport_session(event.ctidTraderAccountId):
                return
            if not handlers:
                continue

            trendbar = map_trendbar(proto_bar, bid_price=bid_price, digits=info.digits)
            if len(handlers) == 1:
                try:
                    await handlers[0](trendbar, transport_session)
                except Exception:
                    logger.exception(
                        "Trendbar handler failed for account=%s symbol_id=%s timeframe=%s",
                        event.ctidTraderAccountId,
                        event.symbolId,
                        timeframe.value,
                    )
                continue

            await asyncio.gather(
                *(handler(trendbar, transport_session) for handler in handlers),
                return_exceptions=True,
            )

    async def _subscribe_spots(self, account_id: int, symbol_id: int) -> None:
        req = ProtoOASubscribeSpotsReq(
            ctidTraderAccountId=account_id, subscribeToSpotTimestamp=True
        )
        req.symbolId.append(symbol_id)
        response = await self._send_account_session_request(account_id, req)
        if isinstance(response, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, response)
            raise RuntimeError(
                f"cTrader subscription failed: {error_res.errorCode}: {error_res.description}"
            )

    async def _unsubscribe_spots(
        self,
        account_id: int,
        symbol_id: int,
    ) -> None:
        req = ProtoOAUnsubscribeSpotsReq(ctidTraderAccountId=account_id)
        req.symbolId.append(symbol_id)
        await self._send_account_session_request(account_id, req)

    async def _subscribe_live_trendbar(
        self, account_id: int, symbol_id: int, timeframe: Timeframe
    ) -> None:
        """Subscribe to live trendbars for a symbol and timeframe."""
        req = ProtoOASubscribeLiveTrendbarReq(
            ctidTraderAccountId=account_id,
            symbolId=symbol_id,
            period=ProtoOATrendbarPeriod.Value(timeframe.value),
        )
        response = await self._send_account_session_request(account_id, req)
        if isinstance(response, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, response)
            raise RuntimeError(
                f"cTrader subscription failed: {error_res.errorCode}: {error_res.description}"
            )

    async def _unsubscribe_live_trendbar(
        self,
        account_id: int,
        symbol_id: int,
        timeframe: Timeframe,
    ) -> None:
        """Unsubscribe from live trendbars for a symbol and timeframe."""
        req = ProtoOAUnsubscribeLiveTrendbarReq(
            ctidTraderAccountId=account_id,
            symbolId=symbol_id,
            period=ProtoOATrendbarPeriod.Value(timeframe.value),
        )
        await self._send_account_session_request(account_id, req)

    async def _send_account_session_request(self, account_id: int, request: Message) -> Message:
        transport_session = self._transport_session(account_id)
        response = await self._send_request(request)
        if transport_session != self._transport_session(account_id):
            raise RuntimeError("cTrader account session changed during request")
        return response

    async def _send_request(
        self,
        message: Message,
        timeout: float | None = None,
        *,
        command_id: str | None = None,
        eligible: Callable[[], bool] | None = None,
        review: object | None = None,
        dispatch_ready: Callable[[], bool] | None = None,
    ) -> Message:
        effective_timeout = timeout if timeout and timeout > 0 else self._request_timeout
        if eligible is None:
            await asyncio.wait_for(self._app_authenticated.wait(), timeout=effective_timeout)
        elif not eligible():
            raise CommandNotSentError()
        timeout_seconds = int(effective_timeout)
        if timeout_seconds <= 0:
            timeout_seconds = 1

        transport_session = self._connection_session
        queued = None
        if command_id and eligible:
            # The acknowledgement can itself change the row. Only guard the write.
            queued = QueuedCommand(
                message,
                lambda: (
                    self._review_current(review)
                    and eligible()
                    and (dispatch_ready is None or dispatch_ready())
                ),
            )
        deferred = self._client.send(
            queued or message, responseTimeoutInSeconds=timeout_seconds, clientMsgId=command_id
        )
        try:
            response = await self._await_deferred(deferred)
        except Exception as exc:
            if queued and not queued.dispatched:
                raise CommandNotSentError() from exc
            raise
        if eligible and not eligible():
            raise RuntimeError("Account session changed during request")
        if transport_session != self._connection_session:
            raise RuntimeError("cTrader connection changed during request")

        return cast(Message, Protobuf.extract(response))

    async def _await_deferred(self, deferred: Deferred) -> Message:
        if not self._loop:
            raise RuntimeError("Client loop not initialized")

        loop = self._loop
        future: asyncio.Future[Message] = loop.create_future()

        def _resolve(result):
            if not future.done():
                future.set_result(result)

        def _reject(error):
            if not future.done():
                future.set_exception(error)

        def _ok(result):
            loop.call_soon_threadsafe(_resolve, result)

        def _err(failure):
            loop.call_soon_threadsafe(
                _reject,
                failure.value if failure else RuntimeError("cTrader request failed"),
            )

        deferred.addCallbacks(_ok, _err)

        return await future

    async def _authorize_account(self, account_id: int) -> None:
        if account_id in self._authorized_accounts:
            return

        req = ProtoOAAccountAuthReq(
            ctidTraderAccountId=account_id,
            accessToken=self._token(account_id),
        )
        res = await self._send_account_session_request(account_id, req)
        check_account_access(res)
        if isinstance(res, ProtoOAErrorRes):
            raise RuntimeError(f"cTrader account authorization failed (code {res.errorCode})")
        if not isinstance(res, ProtoOAAccountAuthRes) or res.ctidTraderAccountId != account_id:
            raise RuntimeError("Unexpected cTrader account authorization response")
        self._authorized_accounts.add(account_id)

    async def _get_trader(self, account_id: int):
        await self._authorize_account(account_id)

        req = ProtoOATraderReq(ctidTraderAccountId=account_id)
        res = await self._send_request(req)

        if isinstance(res, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, res)
            raise RuntimeError(
                f"cTrader API error (code {error_res.errorCode}): {error_res.description}"
            )

        res = cast(ProtoOATraderRes, res)

        return res.trader

    async def _reconcile(self, account_id: AccountId):
        await self._authorize_account(int(account_id))

        req = ProtoOAReconcileReq(ctidTraderAccountId=int(account_id))
        res = await self._send_request(req)

        if isinstance(res, ProtoOAErrorRes):
            error_res = cast(ProtoOAErrorRes, res)
            raise RuntimeError(
                f"cTrader API error (code {error_res.errorCode}): {error_res.description}"
            )

        res = cast(ProtoOAReconcileRes, res)

        return res

    def _symbol_cache_for(self, account_id: int) -> SymbolCache:
        if account_id not in self._symbol_caches:
            self._symbol_caches[account_id] = SymbolCache()
        return self._symbol_caches[account_id]

    async def _get_symbol(
        self, account_id: int, name: str, expected_symbol_id: int | None = None
    ) -> Symbol:
        cache = self._symbol_cache_for(account_id)
        if expected_symbol_id is not None:
            await cache.ensure_populated(
                account_id, self._authorize_account, self._send_request, force_refresh=True
            )
            descriptor = cache.get_by_name(name.upper())
            if descriptor is None or descriptor.enabled is False:
                raise BrokerInstrumentMismatchError(
                    "Stored broker instrument is no longer available"
                )
            verify_instrument_binding(expected_symbol_id, descriptor.symbol_id)
        symbol = await cache.get_or_fetch_symbol(
            account_id, name, self._authorize_account, self._send_request
        )
        verify_instrument_binding(expected_symbol_id, symbol.symbol_id)
        return symbol

    @staticmethod
    def _is_rate_limit_error(description: str | None) -> bool:
        if not description:
            return False
        lowered = description.lower()
        return "request_frequency_exceeded" in lowered or "rate limit" in lowered
