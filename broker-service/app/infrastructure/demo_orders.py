"""Guard Bot orders with the account's own current spot subscription."""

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


# Additional routes require independent broker qualification for this exact instrument.
VERIFIED_ROUTES: frozenset[tuple[str, str, str, str]] = frozenset()


def verified_route(environment, account, instrument, symbol):
    return (environment == "demo" and symbol == "BTCUSD") or (
        environment,
        account,
        instrument,
        symbol,
    ) in VERIFIED_ROUTES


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


class Resting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["submit", "update", "cancel", "protect"]
    kind: Literal["LIMIT", "STOP"] | None = None
    price: str | None = None
    expiry: int | None = None
    target: Identity | None = None
    remaining: Units | None = None
    stop: str | None = None
    profit: str | None = None

    def review(self, command):
        return Intervention.model_validate(
            dict(
                accountId=command.account_id,
                instrumentId=command.instrument_id,
                environment=command.environment,
                commandId=command.command_id,
                targetId=self.target,
                side=command.side,
                action="close" if self.action == "protect" else "cancel",
                remaining=self.remaining,
                quantity=None,
            )
        )

    def fields(self, digits):
        fields = {}
        for name, value in (("stopLoss", self.stop), ("takeProfit", self.profit)):
            if value is not None:
                fields[name] = checked_price(value, digits)
        if self.action == "protect":
            return fields
        if not self.kind or self.price is None:
            raise ValueError("Missing entry price or type")
        fields["limitPrice" if self.kind == "LIMIT" else "stopPrice"] = checked_price(
            self.price, digits
        )
        if self.expiry is not None:
            if self.expiry <= time.time_ns() // 1_000_000:
                raise ValueError("Entry expired")
            fields["expirationTimestamp"] = self.expiry
        return fields

    async def request(self, command, send, digits):
        account = int(command.account_id)
        if self.action == "submit":
            if not self.kind:
                raise ValueError("Missing order type")
            return api.ProtoOANewOrderReq(
                ctidTraderAccountId=account,
                symbolId=int(command.instrument_id),
                volume=int(Decimal(command.quantity) * 100),
                orderType=model.ProtoOAOrderType.Value(self.kind),
                tradeSide=model.ProtoOATradeSide.Value(command.side),
                clientOrderId=str(command.command_id),
                timeInForce=model.ProtoOATimeInForce.Value(
                    "GOOD_TILL_DATE" if self.expiry else "GOOD_TILL_CANCEL"
                ),
                **self.fields(digits),
            )
        review = self.review(command)
        book = await send(api.ProtoOAReconcileReq(ctidTraderAccountId=account))
        if not isinstance(book, api.ProtoOAReconcileRes) or book.ctidTraderAccountId != account:
            raise ValueError("Account unavailable")
        review.verify_target(book)
        target = int(review.target_id)
        if self.action == "cancel":
            return api.ProtoOACancelOrderReq(ctidTraderAccountId=account, orderId=target)
        if self.action == "protect":
            return api.ProtoOAAmendPositionSLTPReq(
                ctidTraderAccountId=account, positionId=target, **self.fields(digits)
            )
        return api.ProtoOAAmendOrderReq(
            ctidTraderAccountId=account,
            orderId=target,
            volume=int(Decimal(command.quantity) * 100),
            **self.fields(digits),
        )


def checked_price(value, digits):
    price = Decimal(value)
    if (
        not price.is_finite()
        or price <= 0
        or price.scaleb(digits) % 1
        or Decimal(str(float(price))) != price
    ):
        raise ValueError("Price cannot be represented at the instrument tick size")
    return float(price)


class DemoOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: Literal["demo", "live"] = "demo"
    symbol: str = "BTCUSD"
    command_id: UUID
    account_id: Identity
    instrument_id: Identity
    boundary_ms: int
    quantity: Units
    side: Literal["BUY", "SELL"]
    close_id: Identity | None = None
    position_quantity: Units | None = None
    netted: bool = False
    sizing_check: Literal["market", "margin"] | None = None
    resting: Resting | None = None
    stop_distance: Distance | None = None
    target_distance: Distance | None = None

    def close(self):
        return Intervention.model_validate(
            dict(
                accountId=self.account_id,
                instrumentId=self.instrument_id,
                environment=self.environment,
                commandId=self.command_id,
                targetId=self.close_id,
                action="close",
                quantity=self.quantity,
                remaining=self.position_quantity or self.quantity,
                side="SELL" if self.side == "BUY" else "BUY",
            )
        )

    def references_row_in(self, event):
        if self.resting and self.resting.target:
            return self.resting.review(self).references_row_in(event)
        return bool(self.close_id and self.close().references_row_in(event))

    async def verify(self, send, quotes, session):
        symbol = await self.instrument(send, quotes, session)
        return symbol.digits

    async def sizing(self, send, quotes, session):
        symbol = await self.instrument(send, quotes, session)
        account = int(self.account_id)
        if self.sizing_check == "market":

            def price(side):
                raw = quotes.sides[account, symbol.symbolId, side][2]
                return format(Decimal(raw) / 100000, "f")

            return dict(
                tick_size=format(Decimal(1).scaleb(-symbol.digits), "f"),
                bid=price("bid"),
                ask=price("ask"),
                min_volume=format(Decimal(symbol.minVolume) / 100, "f"),
                max_volume=format(Decimal(symbol.maxVolume) / 100, "f"),
                step_volume=format(Decimal(symbol.stepVolume) / 100, "f"),
            )
        volume = int(Decimal(self.quantity) * 100)
        response = await send(
            api.ProtoOAExpectedMarginReq(
                ctidTraderAccountId=account, symbolId=symbol.symbolId, volume=[volume]
            )
        )
        field = "buyMargin" if self.side == "BUY" else "sellMargin"
        if (
            not isinstance(response, api.ProtoOAExpectedMarginRes)
            or response.ctidTraderAccountId != account
            or len(response.margin) != 1
            or response.margin[0].volume != volume
            or not response.margin[0].HasField(field)
            or not response.HasField("moneyDigits")
            or not 0 <= response.moneyDigits <= 18
        ):
            raise ValueError("Broker margin unavailable")
        amount = Decimal(getattr(response.margin[0], field)).scaleb(-response.moneyDigits)
        if amount < 0:
            raise ValueError("Invalid broker margin")
        return dict(margin=format(amount, "f"))

    async def instrument(self, send, quotes, session):
        account = int(self.account_id)
        instrument = int(self.instrument_id)
        try:
            response = await send(
                api.ProtoOASymbolByIdReq(ctidTraderAccountId=account, symbolId=[instrument])
            )
        except (RuntimeError, TimeoutError) as exc:
            raise ValueError("Could not verify the instrument and session") from exc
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
            or symbol.maxVolume < symbol.minVolume
            or (
                self.sizing_check != "market"
                and (
                    not symbol.minVolume <= volume <= symbol.maxVolume or volume % symbol.stepVolume
                )
            )
        ):
            raise ValueError("Check the instrument volume limits and increment")
        if not quotes.ready(self, session, symbol.digits):
            raise ValueError("Waiting for a fresh tradable quote")
        return symbol

    async def submit(self, send, quotes, session):
        if self.sizing_check:
            raise ValueError("Sizing checks cannot place orders")
        if self.position_quantity is not None and (
            not self.close_id or Decimal(self.position_quantity) < Decimal(self.quantity)
        ):
            raise ValueError("Invalid position size for reduction")
        if self.resting and self.close_id:
            raise ValueError("Conflicting Bot actions")
        if self.resting and self.resting.action == "cancel":
            return await self.resting.review(self).submit(send)
        digits = await self.verify(send, quotes, session)
        send = partial(send, dispatch_ready=lambda: quotes.ready(self, session, digits))
        if self.close_id:
            result = await self.close().submit(send)
            if "orderId" in result:
                result["order_id"] = result.pop("orderId")
            return result
        if self.resting:
            request = await self.resting.request(self, send, digits)
        else:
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
        return self.acknowledgement(result)

    def acknowledgement(self, result):
        if isinstance(result, api.ProtoOAExecutionEvent) and result.ctidTraderAccountId == int(
            self.account_id
        ):
            if model.ProtoOAExecutionType.Name(result.executionType) in {
                "ORDER_REJECTED",
                "ORDER_CANCEL_REJECTED",
            }:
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
