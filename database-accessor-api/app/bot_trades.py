"""One market command per execution, signal and leg, with account-scoped deals."""

from datetime import datetime, timezone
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


class ExactNumber(TypeDecorator):
    impl = Numeric
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return String() if dialect.name == "sqlite" else Numeric()

    def process_bind_param(self, value, dialect):
        return str(value) if dialect.name == "sqlite" else value


number = ExactNumber()
commands = Table(
    "bot_commands",
    metadata,
    Column("command_id", Uuid, primary_key=True),
    Column("execution_id", String, ForeignKey("bot_executions.execution_id")),
    Column("boundary_ms", BigInteger),
    Column("side", String),
    Column("quantity", number),
    Column("close_id", BigInteger),
    Column("stop_distance", number),
    Column("target_distance", number),
    Column("status", String),
    Column("order_id", BigInteger),
    Column("reason", String),
)
Index(
    "bot_signal_admission",
    commands.c.execution_id,
    commands.c.boundary_ms,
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
    Column("position_id", BigInteger),
    Column("quantity", number),
    Column("price", number),
    Column("executed_at", DateTime(timezone=True)),
)

Identity = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
Units = Annotated[str, Field(pattern=r"^[0-9]{1,17}(\.[0-9]{1,2})?$")]


class Command(BaseModel):
    execution_id: UUID
    command_id: UUID
    boundary_ms: int
    side: Literal["BUY", "SELL"]
    quantity: Units
    close_id: Identity | None = None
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
    status: Literal["pending", "rejected", "unknown"] = "pending"
    order_id: Identity | None = None
    reason: str | None = None
    fill: Fill | None = None


async def reserve(db, command: Command):
    if not 0 < Decimal(command.quantity) * 100 < 2**63:
        raise HTTPException(422, "Invalid command volume")
    try:
        await db.execute(
            insert(commands).values(
                command_id=command.command_id,
                execution_id=str(command.execution_id),
                boundary_ms=command.boundary_ms,
                side=command.side,
                quantity=Decimal(command.quantity),
                stop_distance=command.stop_distance,
                target_distance=command.target_distance,
                status="pending",
                close_id=int(command.close_id) if command.close_id else None,
            )
        )
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Signal already consumed") from exc


async def save_fill(db, account, command, fill: Fill):
    key = dict(**account, deal_id=int(fill.deal_id))
    existing = (await db.execute(select(fills).filter_by(**key))).mappings().one_or_none()
    if existing is not None:
        if existing["command_id"] != command["command_id"]:
            raise HTTPException(409, "Deal already attributed")
        return command["status"]
    if command["close_id"] and command["close_id"] != int(fill.position_id):
        raise HTTPException(409, "Position mismatch")
    prior = await db.execute(select(fills.c.quantity).filter_by(command_id=command["command_id"]))
    total = sum((Decimal(v) for v in prior.scalars()), Decimal(fill.quantity))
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
    order = outcome.fill.order_id if outcome.fill else outcome.order_id
    if order and command["order_id"] not in (None, int(order)):
        raise HTTPException(409, "Order mismatch")
    if outcome.fill:
        status = await save_fill(db, account, command, outcome.fill)
    elif command["status"] in ("partial", "filled", "rejected"):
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
        .order_by(commands.c.boundary_ms, commands.c.close_id.is_(None))
    )
    trades = {}
    for row in rows.mappings():
        trade: dict = {key: str(value) for key, value in row.items() if value is not None}
        trade.update(boundary_ms=row["boundary_ms"], fills=[])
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
