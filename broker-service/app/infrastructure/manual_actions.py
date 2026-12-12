"""Translate an account row intervention into a single cTrader command."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from app.infrastructure.ctrader_protocol import CommandNotSentError
from ctrader_open_api.messages import OpenApiMessages_pb2 as api
from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

Identity = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
Units = Annotated[str, Field(pattern=r"^[0-9]{1,17}(\.[0-9]{1,2})?$")]


class Intervention(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")
    environment: Literal["demo", "live"]
    account_id: Identity
    command_id: UUID
    instrument_id: Identity
    target_id: Identity
    action: Literal["close", "cancel"]
    side: Literal["BUY", "SELL"]
    remaining: Units
    quantity: Units | None
    order_id: Identity | None = None

    @property
    def volume(self) -> int:
        return int(Decimal(self.quantity or "0") * 100)

    def verify_size(self, symbol) -> None:
        def allowed(volume: int) -> bool:
            return volume >= symbol.minVolume and volume % symbol.stepVolume == 0

        remainder = int(Decimal(self.remaining) * 100) - self.volume
        if (
            min(symbol.minVolume, symbol.stepVolume) <= 0
            or self.volume > symbol.maxVolume
            or not allowed(self.volume)
            or (remainder and not allowed(remainder))
        ):
            raise ValueError("Check the instrument’s volume limits, increment and remaining size.")

    def references_row_in(self, event: api.ProtoOAExecutionEvent) -> bool:
        if int(self.account_id) != event.ctidTraderAccountId:
            return False
        target = int(self.target_id)
        if self.action == "cancel":
            return target in (event.order.orderId, event.deal.orderId)
        return target in (event.position.positionId, event.order.positionId, event.deal.positionId)

    def verify_target(self, book) -> None:
        if self.action == "close":
            row = next((p for p in book.position if str(p.positionId) == self.target_id), None)
            executed = 0
        else:
            row = next((o for o in book.order if str(o.orderId) == self.target_id), None)
            executed = row.executedVolume if row else 0
        if (
            not row
            or str(row.tradeData.symbolId) != self.instrument_id
            or model.ProtoOATradeSide.Name(row.tradeData.tradeSide) != self.side
            or row.tradeData.volume - executed != Decimal(self.remaining) * 100
        ):
            raise ValueError("Account row changed. Refresh and review the current size.")

    async def submit(self, send) -> dict:
        try:
            request = await self.prepare_request(send)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                "Could not verify the instrument and account. Refresh before trading."
            ) from exc
        try:
            result = await send(request, command_id=str(self.command_id))
            return self.acknowledgement(result)
        except CommandNotSentError:
            raise
        except Exception:
            return {"status": "unknown"}

    async def prepare_request(
        self, send
    ) -> api.ProtoOAClosePositionReq | api.ProtoOACancelOrderReq:
        account = int(self.account_id)
        target = int(self.target_id)
        if self.action == "close":
            symbols = await send(
                api.ProtoOASymbolByIdReq(
                    ctidTraderAccountId=account, symbolId=[int(self.instrument_id)]
                )
            )
            if (
                not isinstance(symbols, api.ProtoOASymbolByIdRes)
                or symbols.ctidTraderAccountId != account
            ):
                raise RuntimeError("Instrument unavailable")
            symbol = next(s for s in symbols.symbol if str(s.symbolId) == self.instrument_id)
            self.verify_size(symbol)
            request = api.ProtoOAClosePositionReq(
                ctidTraderAccountId=account, positionId=target, volume=self.volume
            )
        else:
            request = api.ProtoOACancelOrderReq(ctidTraderAccountId=account, orderId=target)
        book = await send(api.ProtoOAReconcileReq(ctidTraderAccountId=account))
        if not isinstance(book, api.ProtoOAReconcileRes) or book.ctidTraderAccountId != account:
            raise RuntimeError("Account unavailable")
        self.verify_target(book)
        return request

    def acknowledgement(self, result) -> dict:
        if isinstance(result, api.ProtoOAOrderErrorEvent):
            target = result.positionId if self.action == "close" else result.orderId
            if str(result.ctidTraderAccountId) != self.account_id or str(target) != self.target_id:
                return {"status": "unknown"}
            return {"status": "rejected", "reason": result.errorCode or "Broker rejected request"}
        if isinstance(result, api.ProtoOAErrorRes):
            return {"status": "rejected", "reason": result.errorCode}
        if (
            isinstance(result, api.ProtoOAExecutionEvent)
            and str(result.ctidTraderAccountId) == self.account_id
        ):
            if model.ProtoOAExecutionType.Name(result.executionType) in {
                "ORDER_REJECTED",
                "ORDER_CANCEL_REJECTED",
            }:
                return {
                    "status": "rejected",
                    "reason": result.errorCode or "Broker rejected request",
                }
            if result.order.orderId:
                return {"status": "pending", "orderId": str(result.order.orderId)}
        return {"status": "unknown"}

    async def readback(self, send) -> dict:
        account = int(self.account_id)
        identity = self.target_id if self.action == "cancel" else self.order_id
        if not identity:
            # Close requests lack a durable clientOrderId. Never attribute an external deal.
            return {"status": "unknown"}
        history = await send(
            api.ProtoOAOrderDetailsReq(ctidTraderAccountId=account, orderId=int(identity))
        )
        if (
            not isinstance(history, api.ProtoOAOrderDetailsRes)
            or history.ctidTraderAccountId != account
            or str(history.order.orderId) != identity
            or str(history.order.tradeData.symbolId) != self.instrument_id
        ):
            return {"status": "unknown"}
        return self.outcome(history)

    def outcome(self, history) -> dict:
        order = history.order
        state = model.ProtoOAOrderStatus.Name(order.orderStatus)
        if self.action == "cancel":
            if state == "ORDER_STATUS_CANCELLED":
                return {"status": "confirmed"}
            if state != "ORDER_STATUS_ACCEPTED":
                return {
                    "status": "rejected",
                    "reason": f"Order already {state.split('_')[-1].lower()}",
                }
        elif order.closingOrder and str(order.positionId) == self.target_id:
            fills = {
                deal.dealId: deal.filledVolume
                for deal in history.deal
                if deal.orderId == order.orderId
                and deal.positionId == order.positionId
                and str(deal.symbolId) == self.instrument_id
            }
            if state == "ORDER_STATUS_FILLED" and sum(fills.values()) == self.volume:
                return {"status": "confirmed"}
            if state in {"ORDER_STATUS_REJECTED", "ORDER_STATUS_EXPIRED", "ORDER_STATUS_CANCELLED"}:
                return {
                    "status": "rejected",
                    "reason": f"Close order {state.split('_')[-1].lower()}. Review fills.",
                }
        return {"status": "unknown"}
