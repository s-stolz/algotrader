"""One account-bound broker read, preserving cTrader precision at the HTTP boundary."""

import time
from collections import defaultdict
from decimal import Decimal
from typing import Any, Awaitable, Callable

from app.infrastructure.ctrader_symbol_cache import SymbolCache
from app.infrastructure.demo_orders import verified_route
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
from google.protobuf.message import Message


class AccountAccessDeniedError(RuntimeError):
    """The broker explicitly rejected account access."""


def check_account_access(response: Message) -> None:
    if isinstance(response, api.ProtoOAErrorRes) and response.errorCode in {
        "CH_ACCESS_TOKEN_INVALID",
        "OA_AUTH_TOKEN_EXPIRED",
        "ACCOUNT_NOT_AUTHORIZED",
    }:
        raise AccountAccessDeniedError(
            f"cTrader account authorization failed (code {response.errorCode})"
        )


def amount(value: int, digits: int) -> Decimal:
    return Decimal(value).scaleb(-digits)


def used_margin(positions, trader, digits: int) -> Decimal | None:
    sides = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for position in positions:
        if not position.HasField("usedMargin"):
            return None
        data = position.tradeData
        scale = position.moneyDigits if position.HasField("moneyDigits") else digits
        sides[data.symbolId][data.tradeSide - 1] += amount(position.usedMargin, scale)
    mode = model.ProtoOATotalMarginCalculationType.Name(trader.totalMarginCalculationType)
    total = Decimal(0)
    for buy, sell in sides.values():
        total += {"MAX": max(buy, sell), "SUM": buy + sell, "NET": abs(buy - sell)}[mode]
    return total


def protection_exit(order, deal) -> dict[str, str]:
    if (
        order
        and model.ProtoOAOrderType.Name(order.orderType) == "STOP_LOSS_TAKE_PROFIT"
        and not order.isStopOut
        and order.orderId == deal.orderId
        and deal.positionId
        and order.positionId == deal.positionId
    ):
        return {"protectionExit": "1"}
    return {}


def position_protections(position) -> dict[str, str]:
    return {
        name: format(Decimal(str(getattr(position, name))), "f")
        for name in ("stopLoss", "takeProfit")
        if position.HasField(name) and getattr(position, name) > 0
    }


def activity(symbols: SymbolCache, identity: int, trade, volume: int, price, timestamp) -> dict:
    symbol = symbols.get_by_id(trade.symbolId)
    return {
        "id": str(identity),
        "instrumentId": str(trade.symbolId),
        "symbol": symbol.symbol_name if symbol else str(trade.symbolId),
        "side": model.ProtoOATradeSide.Name(trade.tradeSide),
        "quantity": str(amount(volume, 2)),
        "price": format(Decimal(str(price)), "f") if price else None,
        "time": timestamp or None,
    }


def deal_evidence(deal):
    return (
        deal.orderId,
        deal.positionId,
        deal.symbolId,
        deal.tradeSide,
        deal.filledVolume,
        deal.executionPrice,
        deal.executionTimestamp,
    )


async def read_history(
    account: int, now: int, history_from: int | None, read
) -> tuple[int, dict, dict[int, Any]]:
    week = 7 * 86400000
    start = now - week
    if history_from is not None:
        if not 0 <= history_from <= now:
            raise RuntimeError("Invalid history boundary")
        start = min(start, history_from)
    deals = {}
    orders = {}
    async for page in history_pages(
        account, start, now, read, api.ProtoOADealListReq, api.ProtoOADealListRes
    ):
        for deal in page.deal:
            prior = deals.get(deal.dealId)
            if prior and deal_evidence(prior) != deal_evidence(deal):
                raise RuntimeError("Conflicting broker deal history")
            deals[deal.dealId] = deal
    # An order and its fills may fall on opposite sides of a page boundary.
    async for page in history_pages(
        account, start, now, read, api.ProtoOAOrderListReq, api.ProtoOAOrderListRes
    ):
        for order in page.order:
            remember_order(orders, order)
    return start, {key: deal for key, deal in deals.items() if deal.filledVolume > 0}, orders


def remember_order(orders, order):
    prior = orders.get(order.orderId)
    if prior is None or order.utcLastUpdateTimestamp > prior.utcLastUpdateTimestamp:
        orders[order.orderId] = order
    elif order.utcLastUpdateTimestamp == prior.utcLastUpdateTimestamp and order_evidence(
        order
    ) != order_evidence(prior):
        raise RuntimeError("Conflicting broker order history")


def order_evidence(order):
    return dict(
        id=str(order.orderId),
        clientOrderId=order.clientOrderId or None,
        status=model.ProtoOAOrderStatus.Name(order.orderStatus),
        instrumentId=str(order.tradeData.symbolId),
        side=model.ProtoOATradeSide.Name(order.tradeData.tradeSide),
        positionId=str(order.positionId) if order.positionId else None,
        quantity=str(amount(order.tradeData.volume - order.executedVolume, 2)),
        executedQuantity=str(amount(order.executedVolume, 2)),
        time=order.utcLastUpdateTimestamp,
    )


async def history_pages(account, start, now, read, request, response):
    week = 7 * 86400000
    windows = [(start, now)]
    while windows:
        low, high = windows.pop()
        if high - low > week:
            windows.extend([(low, high - week), (high - week, high)])
            continue
        page = await read(
            request(ctidTraderAccountId=account, fromTimestamp=low, toTimestamp=high), response
        )
        yield page
        if page.hasMore:
            # Time windows overlap so tied executions survive either page ordering.
            if high - low <= 1:
                raise RuntimeError("Broker history is incomplete")
            middle = (low + high) // 2
            windows.extend([(low, middle), (middle, high)])


async def read_snapshot(
    account: int,
    environment: str,
    token: str,
    send: Callable[[Message], Awaitable[Message]],
    authorize: Callable[[int], Awaitable[None]],
    symbols: SymbolCache,
    history_from: int | None = None,
) -> dict[str, Any]:
    access = await send(api.ProtoOAGetAccountListByAccessTokenReq(accessToken=token))
    check_account_access(access)
    if not isinstance(access, api.ProtoOAGetAccountListByAccessTokenRes):
        raise RuntimeError("Unexpected cTrader account list response")
    if not any(
        entry.ctidTraderAccountId == account and entry.isLive == (environment == "live")
        for entry in access.ctidTraderAccount
    ):
        raise PermissionError("Account unauthorized")
    await authorize(account)

    async def read(request, expected) -> Any:
        response = await send(request)
        check_account_access(response)
        if (
            not isinstance(response, expected)
            or getattr(response, "ctidTraderAccountId", None) != account
        ):
            raise RuntimeError("Unexpected account response")
        return response

    async def read_symbols(request: Message) -> Message:
        return await read(request, api.ProtoOASymbolsListRes)

    await symbols.ensure_populated(account, authorize, read_symbols)
    assets = await read(
        api.ProtoOAAssetListReq(ctidTraderAccountId=account), api.ProtoOAAssetListRes
    )
    now = time.time_ns() // 1_000_000
    start, deals, history = await read_history(account, now, history_from, read)
    clients = {key: order.clientOrderId for key, order in history.items() if order.clientOrderId}
    trader = (
        await read(api.ProtoOATraderReq(ctidTraderAccountId=account), api.ProtoOATraderRes)
    ).trader
    if trader.ctidTraderAccountId != account:
        raise RuntimeError("Unexpected trader")
    book = await read(api.ProtoOAReconcileReq(ctidTraderAccountId=account), api.ProtoOAReconcileRes)
    pnl = await read(
        api.ProtoOAGetPositionUnrealizedPnLReq(ctidTraderAccountId=account),
        api.ProtoOAGetPositionUnrealizedPnLRes,
    )
    if {p.positionId for p in book.position} != {v.positionId for v in pnl.positionUnrealizedPnL}:
        raise RuntimeError("Positions changed during valuation")

    digits = trader.moneyDigits if trader.HasField("moneyDigits") else 2
    balance = amount(trader.balance, digits)
    unrealized = amount(sum(v.netUnrealizedPnL for v in pnl.positionUnrealizedPnL), pnl.moneyDigits)
    gross = amount(sum(v.grossUnrealizedPnL for v in pnl.positionUnrealizedPnL), pnl.moneyDigits)
    instruments = {p.tradeData.symbolId for p in book.position}
    instruments.update(
        market.symbol_id
        for market in symbols.get_all_descriptors()
        if market.enabled
        and verified_route(environment, str(account), str(market.symbol_id), market.symbol_name)
    )
    routes = await conversion_routes(account, symbols, instruments, trader.depositAssetId, read)
    equity = balance + unrealized
    margin = used_margin(book.position, trader, digits)
    can_trade = (
        access.HasField("permissionScope")
        and model.ProtoOAClientPermissionScope.Name(access.permissionScope) == "SCOPE_TRADE"
        and model.ProtoOAAccessRights.Name(trader.accessRights) == "FULL_ACCESS"
    )
    return {
        "accountId": str(account),
        "broker": trader.brokerName,
        "environment": environment,
        "mode": model.ProtoOAAccountType.Name(trader.accountType),
        "permission": "Trading" if can_trade else "Monitoring only",
        "currency": next(
            (a.name for a in assets.asset if a.assetId == trader.depositAssetId), None
        ),
        "balanceVersion": trader.balanceVersion,
        "balance": str(balance),
        "valuation": dict(
            routes=routes,
            digits=digits,
            costs=str(unrealized - gross),
            margins={
                str(p.positionId): str(
                    amount(p.usedMargin, p.moneyDigits if p.HasField("moneyDigits") else digits)
                )
                for p in book.position
                if p.HasField("usedMargin")
            },
            marginMode=model.ProtoOATotalMarginCalculationType.Name(
                trader.totalMarginCalculationType
            ),
        ),
        "equity": str(equity),
        "unrealized": str(unrealized),
        "usedMargin": str(margin) if margin is not None else None,
        "freeMargin": str(equity - margin) if margin is not None else None,
        "time": now,
        "positionUpdates": {str(p.positionId): p.utcLastUpdateTimestamp for p in book.position},
        "orderUpdates": {str(o.orderId): o.utcLastUpdateTimestamp for o in book.order},
        "orderHistory": [order_evidence(order) for order in history.values()],
        "protections": {
            str(p.positionId): {
                key: format(Decimal(str(getattr(p, key))), "f") if p.HasField(key) else None
                for key in ("stopLoss", "takeProfit")
            }
            for p in book.position
        },
        "positions": [
            activity(
                symbols,
                p.positionId,
                p.tradeData,
                p.tradeData.volume,
                p.price,
                p.tradeData.openTimestamp,
            )
            | position_protections(p)
            for p in book.position
        ],
        "orders": [
            activity(
                symbols,
                o.orderId,
                o.tradeData,
                o.tradeData.volume - o.executedVolume,
                o.limitPrice or o.stopPrice,
                o.tradeData.openTimestamp,
            )
            | {"clientOrderId": o.clientOrderId or None}
            for o in book.order
        ],
        "deals": [
            dict(
                activity(
                    symbols, d.dealId, d, d.filledVolume, d.executionPrice, d.executionTimestamp
                ),
                orderId=str(d.orderId),
                clientOrderId=clients.get(d.orderId),
                positionId=str(d.positionId),
                **protection_exit(history.get(d.orderId), d),
            )
            for d in sorted(deals.values(), key=lambda deal: deal.executionTimestamp, reverse=True)
        ],
        "moreDeals": False,
        "historyFrom": start,
    }


async def conversion_routes(
    account: int, symbols: SymbolCache, instruments, deposit: int, read
) -> dict:
    paths: dict[int, list[str]] = {deposit: []}
    routes = {}
    for symbol_id in instruments:
        symbol = symbols.get_by_id(symbol_id)
        if not symbol or not symbol.quote_asset_id:
            continue
        asset = symbol.quote_asset_id
        if asset not in paths:
            response = await read(
                api.ProtoOASymbolsForConversionReq(
                    ctidTraderAccountId=account, firstAssetId=asset, lastAssetId=deposit
                ),
                api.ProtoOASymbolsForConversionRes,
            )
            source = asset
            path = []
            for leg in response.symbol:
                if leg.baseAssetId == source:
                    path.append(str(leg.symbolId))
                    source = leg.quoteAssetId
                elif leg.quoteAssetId == source:
                    path.append(f"-{leg.symbolId}")
                    source = leg.baseAssetId
                else:
                    break
            if source != deposit:
                continue
            paths[asset] = path
        routes[str(symbol_id)] = paths[asset]
    return routes
