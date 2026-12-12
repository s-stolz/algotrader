"""Ordered cTrader account publication. A failed append invalidates continuity."""

import asyncio
import logging
import time
import uuid
from collections.abc import Iterator

from app.infrastructure.account_snapshot import activity, amount
from app.infrastructure.ctrader_symbol_cache import SymbolCache
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
from redis.asyncio import Redis

logger = logging.getLogger(__name__)
Fact = dict[str, str]
INTERRUPTED = {"kind": "interrupted"}


def row(kind, symbols, identity, data, volume, price, timestamp) -> Fact:
    values = activity(symbols, identity, data, volume, price, timestamp)
    del values["symbol"]
    return {"kind": kind, **{k: str(v) for k, v in values.items() if v is not None}}


def balance(data) -> Fact:
    digits = data.moneyDigits if data.HasField("moneyDigits") else 2
    return {
        "kind": "balance",
        "balance": str(amount(data.balance, digits)),
        "version": str(data.balanceVersion),
    }


def execution(event, symbols: SymbolCache) -> Iterator[Fact]:
    if event.HasField("deal") and event.deal.filledVolume > 0:
        d = event.deal
        fill = row(
            "deal", symbols, d.dealId, d, d.filledVolume, d.executionPrice, d.executionTimestamp
        )
        fill.update(orderId=str(d.orderId), positionId=str(d.positionId))
        if event.order.clientOrderId:
            fill["clientOrderId"] = event.order.clientOrderId
        if d.HasField("commission"):
            digits = d.moneyDigits if d.HasField("moneyDigits") else 2
            fill["commission"] = str(amount(d.commission, digits))
        if d.HasField("closePositionDetail"):
            detail = d.closePositionDetail
            digits = detail.moneyDigits if detail.HasField("moneyDigits") else 2
            fill.update(
                grossProfit=str(amount(detail.grossProfit, digits)),
                swap=str(amount(detail.swap, digits)),
            )
        yield fill
        if d.HasField("closePositionDetail"):
            yield balance(d.closePositionDetail)
    if event.HasField("order"):
        yield order_fact(event.order, symbols)
    if event.HasField("position"):
        yield position_fact(event.position, symbols)
    if event.HasField("depositWithdraw"):
        yield balance(event.depositWithdraw)


def order_fact(order, symbols) -> Fact:
    remaining = order.tradeData.volume - order.executedVolume
    timestamp = order.utcLastUpdateTimestamp
    if (
        model.ProtoOAOrderStatus.Name(order.orderStatus) != "ORDER_STATUS_ACCEPTED"
        or remaining <= 0
    ):
        return {"kind": "removeOrder", "id": str(order.orderId), "time": str(timestamp)}
    fact = row(
        "order",
        symbols,
        order.orderId,
        order.tradeData,
        remaining,
        order.limitPrice or order.stopPrice,
        timestamp,
    )
    if order.clientOrderId:
        fact["clientOrderId"] = order.clientOrderId
    return fact


def position_fact(position, symbols) -> Fact:
    timestamp = position.utcLastUpdateTimestamp
    if model.ProtoOAPositionStatus.Name(position.positionStatus) != "POSITION_STATUS_OPEN":
        return {"kind": "removePosition", "id": str(position.positionId), "time": str(timestamp)}
    return row(
        "position",
        symbols,
        position.positionId,
        position.tradeData,
        position.tradeData.volume,
        position.price,
        timestamp,
    )


class AccountPublisher:
    def __init__(self, redis: Redis, environment: str, account: int, limit: int):
        self.redis = redis
        self.key = f"account-events:v1:{environment}:{account}"
        self.session = uuid.uuid4().hex
        self.limit = limit
        self.pending: asyncio.Queue[tuple[Fact, asyncio.Future[str] | None]] = asyncio.Queue(1024)
        self.task: asyncio.Task | None = None

    def receive(self, event, symbols: SymbolCache) -> None:
        try:
            if isinstance(event, api.ProtoOATraderUpdatedEvent):
                self.enqueue(balance(event.trader))
                if event.trader.HasField("accessRights"):
                    self.enqueue(INTERRUPTED)
            else:
                for fact in execution(event, symbols):
                    self.enqueue(fact)
        except Exception:
            logger.exception("Could not encode broker activity")
            self.enqueue(INTERRUPTED)

    def enqueue(self, fact: Fact) -> None:
        if self.task is None:
            return
        if self.pending.full():
            self.discard()
            fact = INTERRUPTED
        self.pending.put_nowait((fact, None))

    def discard(self) -> None:
        while not self.pending.empty():
            _, waiter = self.pending.get_nowait()
            if waiter and not waiter.done():
                waiter.set_exception(RuntimeError("Account stream interrupted"))

    async def checkpoint(self) -> str:
        if self.task is None:
            self.task = asyncio.create_task(self.publish())
        waiter = asyncio.get_running_loop().create_future()
        async with asyncio.timeout(5):
            await self.pending.put(({"kind": "checkpoint"}, waiter))
            return await waiter

    async def publish(self) -> None:
        renew = 0.0
        interrupted = False
        while True:
            waiter = None
            try:
                if interrupted:
                    await self.append(INTERRUPTED)
                    interrupted = False
                try:
                    fact, waiter = await asyncio.wait_for(self.pending.get(), 2)
                except TimeoutError:
                    fact = None
                cursor = await self.append(fact) if fact else None
                if waiter or time.monotonic() >= renew:
                    async with asyncio.timeout(4):
                        await self.redis.set(self.key + ":session", self.session, ex=8)
                    renew = time.monotonic() + 2
                if cursor and waiter and not waiter.done():
                    waiter.set_result(cursor.decode() if isinstance(cursor, bytes) else cursor)
            except Exception:
                interrupted = True
                if waiter and not waiter.done():
                    waiter.set_exception(RuntimeError("Account stream unavailable"))
                logger.warning("Account publication interrupted for %s", self.key)
                await asyncio.sleep(0.5)

    async def append(self, fact: Fact):
        async with asyncio.timeout(4):
            return await self.redis.xadd(self.key, {**fact}, maxlen=self.limit, approximate=True)

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.discard()
