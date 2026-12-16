"""One market command per execution, signal and leg, with account-scoped deals."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from app.models import metadata
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Table,
    Uuid,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.types import TypeDecorator

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def instant(milliseconds):
    if milliseconds is None:
        return None
    try:
        return EPOCH + timedelta(milliseconds=milliseconds)
    except OverflowError as exc:
        raise HTTPException(422, "Invalid broker timestamp") from exc


def timestamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (value - EPOCH) // timedelta(milliseconds=1)


class ExactNumber(TypeDecorator):
    impl = Numeric
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return String() if dialect.name == "sqlite" else Numeric()

    def process_bind_param(self, value, dialect):
        return str(value) if dialect.name == "sqlite" and value is not None else value


number = ExactNumber()
commands = Table(
    "bot_commands",
    metadata,
    Column("command_id", Uuid, primary_key=True),
    Column("execution_id", BigInteger, ForeignKey("bot_executions.execution_id")),
    Column("boundary_at", DateTime(timezone=True)),
    Column("side", String),
    Column("quantity", number),
    Column("equity", number),
    Column("currency", String),
    Column("valued_at", DateTime(timezone=True)),
    Column("close_id", BigInteger),
    Column("position_quantity", number),
    Column("oco_group", String),
    Column("stop_distance", number),
    Column("target_distance", number),
    Column("status", String),
    Column("order_id", BigInteger),
    Column("reason", String),
)
Index(
    "bot_signal_admission",
    commands.c.execution_id,
    commands.c.boundary_at,
    func.coalesce(commands.c.close_id, 0),
    unique=True,
)
fills = Table(
    "bot_fills",
    metadata,
    Column("environment", String, primary_key=True),
    Column("account_id", BigInteger, primary_key=True),
    Column("deal_id", BigInteger, primary_key=True),
    Column("command_id", Uuid, ForeignKey(commands.c.command_id)),
    Column("resting_command_id", Uuid, ForeignKey("resting_commands.command_id")),
    Column("position_id", BigInteger),
    Column("quantity", number),
    Column("price", number),
    Column("executed_at", DateTime(timezone=True)),
)

ExecutionId = Annotated[int, Field(strict=True, gt=0, lt=2**53)]
Identity = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
Units = Annotated[str, Field(pattern=r"^[0-9]{1,17}(\.[0-9]{1,2})?$")]


class Command(BaseModel):
    execution_id: ExecutionId
    command_id: UUID
    boundary_ms: int
    side: Literal["BUY", "SELL"]
    quantity: Units
    equity: str | None = Field(default=None, pattern=r"^[0-9]+(\.[0-9]+)?$")
    currency: str | None = Field(default=None, min_length=1)
    valuation_ms: int | None = Field(default=None, ge=0, lt=253402300800000)
    close_id: Identity | None = None
    reserved_quantity: Units | None = None
    position_quantity: Units | None = None
    oco_group: str | None = Field(default=None, min_length=1)
    stop_distance: Decimal | None = Field(default=None, gt=0)
    target_distance: Decimal | None = Field(default=None, gt=0)


class Fill(BaseModel):
    deal_id: Identity
    order_id: Identity
    position_id: Identity
    quantity: Units
    price: str = Field(pattern=r"^[0-9]+(\.[0-9]+)?$")
    time: int


class Outcome(BaseModel):
    status: Literal["pending", "rejected", "unknown", "cancelled"] = "pending"
    order_id: Identity | None = None
    reason: str | None = None
    fill: Fill | None = None
    executed_quantity: Units | None = None


async def resize_close(db, command: Command, reserved: Decimal):
    quantity = Decimal(command.quantity)
    position = Decimal(command.position_quantity) if command.position_quantity else None
    if not command.close_id or quantity > reserved or (quantity == reserved and not position):
        raise HTTPException(409, "Expected a smaller close")
    # Retrying after a lost storage acknowledgement must keep the original signal slot.
    resized = await db.execute(
        update(commands)
        .filter_by(
            command_id=command.command_id,
            execution_id=command.execution_id,
            boundary_at=instant(command.boundary_ms),
            side=command.side,
            close_id=int(command.close_id),
            status="pending",
            order_id=None,
        )
        .where(commands.c.quantity.in_((reserved, quantity)))
        .where(
            commands.c.position_quantity >= position
            if position is not None
            else commands.c.position_quantity.is_(None)
        )
        .values(quantity=quantity, position_quantity=position)
        .returning(commands.c.command_id)
    )
    if resized.scalar_one_or_none() is None:
        raise HTTPException(409, "Close reservation changed")
    await db.commit()


async def reserve(db, command: Command):
    if not 0 < Decimal(command.quantity) * 100 < 2**63:
        raise HTTPException(422, "Invalid command volume")
    valuation = {}
    if any(v is not None for v in (command.valuation_ms, command.equity, command.currency)):
        if (
            command.close_id
            or command.valuation_ms is None
            or not command.currency
            or not command.equity
            or Decimal(command.equity) <= 0
        ):
            raise HTTPException(422, "Invalid entry valuation")
        valuation = dict(
            equity=Decimal(command.equity),
            currency=command.currency,
            valued_at=datetime.fromtimestamp(command.valuation_ms / 1000, timezone.utc),
        )
    position = Decimal(command.position_quantity) if command.position_quantity else None
    if position is not None and (not command.close_id or position < Decimal(command.quantity)):
        raise HTTPException(422, "Invalid position size for reduction")
    if command.reserved_quantity is not None:
        return await resize_close(db, command, Decimal(command.reserved_quantity))
    intent = dict(
        command_id=command.command_id,
        execution_id=command.execution_id,
        boundary_at=instant(command.boundary_ms),
        side=command.side,
        quantity=Decimal(command.quantity),
        **valuation,
        stop_distance=command.stop_distance,
        target_distance=command.target_distance,
        status="pending",
        close_id=int(command.close_id) if command.close_id else None,
        position_quantity=position,
        oco_group=command.oco_group,
    )
    if command.close_id:
        # The running execution is locked. Only its original writer can know
        # that dispatch has never started, even when this reservation exists.
        previous = await db.execute(
            select(commands).filter_by(**intent, order_id=None).with_for_update()
        )
        if previous.first():
            await db.commit()
            return
    try:
        await db.execute(insert(commands).values(**intent))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Signal already consumed") from exc


def matches_saved_fill(existing, fill: Fill):
    instant = existing["executed_at"]
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return (
        existing["position_id"] == int(fill.position_id)
        and Decimal(existing["quantity"]) == Decimal(fill.quantity)
        and Decimal(existing["price"]) == Decimal(fill.price)
        and round(instant.timestamp() * 1000) == fill.time
    )


async def save_fill(db, account, command, fill: Fill):
    key = dict(**account, deal_id=int(fill.deal_id))
    existing = (await db.execute(select(fills).filter_by(**key))).mappings().one_or_none()
    if existing is not None:
        if existing["command_id"] != command["command_id"]:
            raise HTTPException(409, "Deal already attributed")
        if not matches_saved_fill(existing, fill):
            raise HTTPException(409, "Disputed deal")
        return command["status"]
    if command["close_id"] and command["close_id"] != int(fill.position_id):
        raise HTTPException(409, "Position mismatch")
    prior = await db.execute(
        select(fills.c.position_id, fills.c.quantity).filter_by(command_id=command["command_id"])
    )
    total = Decimal(fill.quantity)
    for position, quantity in prior:
        if position != int(fill.position_id):
            raise HTTPException(409, "Position mismatch")
        total += Decimal(quantity)
    if (
        total > Decimal(command["quantity"])
        or min(Decimal(fill.price), Decimal(fill.quantity)) <= 0
    ):
        raise HTTPException(409, "Disputed deal")
    await db.execute(
        insert(fills).values(
            **key,
            command_id=command["command_id"],
            position_id=int(fill.position_id),
            quantity=Decimal(fill.quantity),
            price=Decimal(fill.price),
            executed_at=datetime.fromtimestamp(fill.time / 1000, timezone.utc),
        )
    )
    return "filled" if total == Decimal(command["quantity"]) else "partial"


async def record(db, account, eligible, command_id, outcome: Outcome):
    row = await db.execute(
        select(commands)
        .filter_by(command_id=command_id)
        .where(commands.c.execution_id.in_(eligible))
        .with_for_update()
    )
    command = row.mappings().one_or_none()
    if not command:
        raise HTTPException(404, "Unknown command")
    if command["status"] == "cancelled":
        return {"status": "cancelled"}
    if outcome.status == "cancelled" and (
        not command["oco_group"]
        or command["close_id"]
        or command["order_id"]
        or command["status"] != "pending"
        or outcome.fill
        or outcome.order_id
        or outcome.executed_quantity
    ):
        raise HTTPException(409, "Only an unsent OCO entry can be cancelled")
    order = outcome.fill.order_id if outcome.fill else outcome.order_id
    if order and command["order_id"] not in (None, int(order)):
        raise HTTPException(409, "Order mismatch")
    if outcome.executed_quantity is not None:
        executed = Decimal(outcome.executed_quantity)
        saved = await db.execute(select(fills.c.quantity).filter_by(command_id=command_id))
        if (
            outcome.fill
            or not order
            or command["status"] not in ("partial", "partially filled")
            or not 0 < executed < Decimal(command["quantity"])
            or executed != sum(Decimal(value) for value in saved.scalars())
        ):
            raise HTTPException(409, "Disputed terminal volume")
        status = "partially filled"
    elif outcome.fill:
        status = await save_fill(db, account, command, outcome.fill)
    elif command["status"] in ("partial", "partially filled", "filled", "rejected"):
        return {"status": command["status"]}
    else:
        status = outcome.status
    await db.execute(
        update(commands)
        .filter_by(command_id=command_id)
        .values(
            order_id=int(order) if order else command["order_id"],
            status=status,
            reason=outcome.reason,
        )
    )
    await db.commit()
    return {"status": status}


async def attach_trades(db, saved):
    runs = {run["execution_id"]: run for bot in saved.values() for run in bot.get("history", [])}
    if not runs:
        return
    rows = await db.execute(
        select(commands)
        .where(commands.c.execution_id.in_(runs.keys()))
        .order_by(commands.c.boundary_at, commands.c.close_id.is_(None))
    )
    trades = {}
    for row in rows.mappings():
        trade: dict = {key: str(value) for key, value in row.items() if value is not None}
        if instant := row["valued_at"]:
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            trade.pop("valued_at")
            trade.update(
                valuation_ms=round(instant.timestamp() * 1000),
                equity=format(Decimal(row["equity"]), "f"),
            )
        trade.pop("boundary_at")
        trade.update(
            execution_id=row["execution_id"], boundary_ms=timestamp(row["boundary_at"]), fills=[]
        )
        runs[row["execution_id"]].setdefault("trades", []).append(trade)
        trades[row["command_id"]] = trade
    if not trades:
        return
    deals = await db.execute(
        select(fills).where(fills.c.command_id.in_(trades.keys())).order_by(fills.c.executed_at)
    )
    for deal in deals.mappings():
        trade = trades[deal["command_id"]]
        instant = deal["executed_at"]
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        trade["fills"].append(
            dict(
                deal_id=str(deal["deal_id"]),
                order_id=trade["order_id"],
                position_id=str(deal["position_id"]),
                quantity=str(deal["quantity"]),
                price=format(Decimal(deal["price"]), "f"),
                time=round(instant.timestamp() * 1000),
            )
        )
