"""Guard market orders with the account's own current spot subscription."""

import time
from decimal import Decimal
from functools import partial
from typing import Annotated, Literal
from uuid import UUID

from app.infrastructure.manual_actions import Identity, Intervention, Units
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
from pydantic import BaseModel, ConfigDict, Field

Distance = Annotated[str, Field(pattern=r"^[0-9]{1,14}(\.[0-9]{1,5})?$")]


def relative_distance(value: str, digits: int) -> int:
    units = Decimal(value) * 100_000
    if not 0 < units < 2**63 or units % 10 ** (5 - digits):
        raise ValueError("Protection must match the instrument tick size")
    return int(units)


class Quotes:
    def __init__(self):
        self.sides = {}

    def observe(self, event, session):
        for side in ("bid", "ask"):
            if event.HasField(side):
                key = event.ctidTraderAccountId, event.symbolId, side
                source, stamp, _ = self.sides.get(key, (None, 0, 0))
                if source != session or event.timestamp >= stamp:
                    self.sides[key] = (session, event.timestamp, getattr(event, side))

    def ready(self, command, session, digits):
        now = time.time_ns() // 1_000_000
        if not 0 <= now - command.boundary_ms <= 30000 or not 0 <= digits <= 5:
            return False
        prices = []
        for side in ("bid", "ask"):
            key = int(command.account_id), int(command.instrument_id), side
            source, stamp, price = self.sides.get(key, (None, 0, 0))
            if (
                source != session
                or not 0 <= now - stamp <= 10000
                or price <= 0
                or price % 10 ** (5 - digits)
            ):
                return False
            prices.append(price)
        return prices[0] <= prices[1]


class DemoOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: UUID
    account_id: Identity
    instrument_id: Identity
    boundary_ms: int
    quantity: Units
    side: Literal["BUY", "SELL"]
    close_id: Identity | None = None
    stop_distance: Distance | None = None
    target_distance: Distance | None = None

    def close(self):
        return Intervention.model_validate(
            dict(
                accountId=self.account_id,
                instrumentId=self.instrument_id,
                environment="demo",
                commandId=self.command_id,
                targetId=self.close_id,
                action="close",
                quantity=self.quantity,
                remaining=self.quantity,
                side="SELL" if self.side == "BUY" else "BUY",
            )
        )

    def references_row_in(self, event):
        return bool(self.close_id and self.close().references_row_in(event))

    async def verify(self, send, quotes, session):
        account = int(self.account_id)
        instrument = int(self.instrument_id)
        try:
            response = await send(
                api.ProtoOASymbolByIdReq(ctidTraderAccountId=account, symbolId=[instrument])
            )
        except (RuntimeError, TimeoutError) as exc:
            raise ValueError("Could not verify the demo instrument and session") from exc
        if (
            not isinstance(response, api.ProtoOASymbolByIdRes)
            or response.ctidTraderAccountId != account
        ):
            raise ValueError("Instrument unavailable")
        symbol = next((s for s in response.symbol if s.symbolId == instrument), None)
        if (
            not symbol
            or not symbol.HasField("digits")
            or symbol.tradingMode != model.ProtoOATradingMode.Value("ENABLED")
        ):
            raise ValueError("Instrument unavailable for trading")
        if (
            self.side == "SELL"
            and self.close_id is None
            and symbol.HasField("enableShortSelling")
            and not symbol.enableShortSelling
        ):
            raise ValueError("Short selling is disabled for this instrument")
        volume = int(Decimal(self.quantity) * 100)
        if (
            min(symbol.stepVolume, symbol.minVolume) <= 0
            or not symbol.minVolume <= volume <= symbol.maxVolume
            or volume % symbol.stepVolume
        ):
            raise ValueError("Check the instrument volume limits and increment")
        if not quotes.ready(self, session, symbol.digits):
            raise ValueError("Waiting for a fresh tradable quote")
        return symbol.digits

    async def submit(self, send, quotes, session):
        digits = await self.verify(send, quotes, session)
        send = partial(send, dispatch_ready=lambda: quotes.ready(self, session, digits))
        if self.close_id:
            result = await self.close().submit(send)
            if "orderId" in result:
                result["order_id"] = result.pop("orderId")
            return result
        request = api.ProtoOANewOrderReq(
            ctidTraderAccountId=int(self.account_id),
            symbolId=int(self.instrument_id),
            orderType=model.ProtoOAOrderType.Value("MARKET"),
            tradeSide=model.ProtoOATradeSide.Value(self.side),
            volume=int(Decimal(self.quantity) * 100),
            clientOrderId=str(self.command_id),
        )
        if self.stop_distance is not None:
            request.relativeStopLoss = relative_distance(self.stop_distance, digits)
        if self.target_distance is not None:
            request.relativeTakeProfit = relative_distance(self.target_distance, digits)
        result = await send(request, command_id=str(self.command_id))
        if isinstance(result, api.ProtoOAExecutionEvent) and result.ctidTraderAccountId == int(
            self.account_id
        ):
            if model.ProtoOAExecutionType.Name(result.executionType) == "ORDER_REJECTED":
                return dict(status="rejected", reason=result.errorCode)
            if result.order.orderId:
                return dict(status="pending", order_id=str(result.order.orderId))
        if (
            isinstance(result, api.ProtoOAOrderErrorEvent)
            and str(result.ctidTraderAccountId) == self.account_id
        ):
            return dict(status="rejected", reason=result.errorCode or "Broker rejected order")
        if isinstance(result, api.ProtoOAErrorRes):
            return dict(status="rejected", reason=result.errorCode)
        return dict(status="unknown")
