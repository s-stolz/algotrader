"""One durable command per instruction, with broker evidence retained after Stop."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from app.bot_trades import Fill, Identity, Units, fills, matches_saved_fill, number
from app.models import metadata
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

commands = Table(
    "resting_commands",
    metadata,
    Column("sequence", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("command_id", Uuid, unique=True, nullable=False),
    Column("execution_id", String, ForeignKey("bot_executions.execution_id")),
    Column("boundary_at", DateTime(timezone=True)),
    Column("signal_at", DateTime(timezone=True)),
    Column("entry", String),
    Column("oco_group", String),
    Column("executed_quantity", number),
    Column("action", String),
    Column("side", String),
    Column("quantity", number),
    Column("equity", number),
    Column("currency", String),
    Column("valued_at", DateTime(timezone=True)),
    Column("target", BigInteger),
    Column("target_remaining", number),
    Column("kind", String),
    Column("price", number),
    Column("expires_at", DateTime(timezone=True)),
    Column("stop", number),
    Column("profit", number),
    Column("status", String),
    Column("order_id", BigInteger),
    Column("reason", String),
    Column("remaining", number),
    Column("consumed", Boolean),
    UniqueConstraint("execution_id", "boundary_at", "entry", "action"),
)

Price = Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)?$")]
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class Instruction(BaseModel):
    action: Literal["submit", "update", "cancel", "protect"]
    target: Identity | None = None
    remaining: Units | None = None
    price: Price | None = None
    kind: Literal["LIMIT", "STOP"] | None = None
    expiry: int | None = None
    stop: Price | None = None
    profit: Price | None = None


class Intent(BaseModel):
    reserve_only: bool = False
    execution_id: UUID
    command_id: UUID
    boundary_ms: int
    signal_ms: int
    entry: str
    oco_group: str | None = Field(default=None, min_length=1)
    side: Literal["BUY", "SELL"]
    quantity: Units
    resting: Instruction
    equity: Price | None = None
    currency: str | None = Field(default=None, min_length=1)
    valuation_ms: int | None = Field(default=None, ge=0, lt=253402300800000)


class Outcome(BaseModel):
    status: Literal[
        "pending", "accepted", "rejected", "unknown", "partial", "filled", "expired", "cancelled"
    ]
    order_id: Identity | None = None
    reason: str | None = None
    remaining: Units | None = None
    fills: list[Fill] = []
    executed_quantity: Units | None = None
    consumed: bool | None = None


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


def broker_id(value):
    if value is None:
        return None
    if int(value) >= 2**63:
        raise HTTPException(422, "Invalid broker identity")
    return int(value)


def decimal(value):
    return Decimal(value) if value is not None else None


async def reserve(db, command: Intent):
    instruction = command.resting
    if any(v is not None for v in (command.valuation_ms, command.equity, command.currency)):
        if (
            instruction.action not in ("submit", "update")
            or command.valuation_ms is None
            or not command.currency
            or not command.equity
            or Decimal(command.equity) <= 0
        ):
            raise HTTPException(422, "Invalid entry valuation")
    if not 0 < Decimal(command.quantity) * 100 < 2**63:
        raise HTTPException(422, "Invalid command volume")
    status = "reserved" if command.reserve_only else "pending"
    try:
        await db.execute(
            insert(commands).values(
                command_id=command.command_id,
                execution_id=str(command.execution_id),
                boundary_at=instant(command.boundary_ms),
                signal_at=instant(command.signal_ms),
                entry=command.entry,
                oco_group=command.oco_group,
                side=command.side,
                quantity=Decimal(command.quantity),
                equity=decimal(command.equity),
                currency=command.currency,
                valued_at=instant(command.valuation_ms),
                action=instruction.action,
                kind=instruction.kind,
                target=broker_id(instruction.target),
                target_remaining=decimal(instruction.remaining),
                price=decimal(instruction.price),
                expires_at=instant(instruction.expiry),
                stop=decimal(instruction.stop),
                profit=decimal(instruction.profit),
                status=status,
            )
        )
        await db.commit()
        return status
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Instruction already reserved") from exc


async def cancellation_required(db, original):
    consumed = select(commands.c.command_id).filter_by(
        execution_id=original["execution_id"],
        action="submit",
        signal_at=original["signal_at"],
        consumed=True,
    )
    if (await db.execute(consumed.limit(1))).first():
        return True

    group = original["oco_group"]
    if not group:
        return False
    sibling = (
        select(commands.c.command_id)
        .filter_by(
            execution_id=original["execution_id"],
            action="submit",
            oco_group=group,
        )
        .where(
            commands.c.command_id != original["command_id"],
            commands.c.status.in_(("filled", "rejected"))
            | (commands.c.executed_quantity > 0)
            | select(fills).where(fills.c.resting_command_id == commands.c.command_id).exists(),
        )
    )
    return (await db.execute(sibling)).first() is not None


async def new_fills(db, account, prior, outcome):
    command_id = prior["command_id"]
    incoming = {broker_id(fill.deal_id): fill for fill in outcome.fills}
    if len(incoming) != len(outcome.fills):
        raise HTTPException(409, "Duplicate deal")
    if incoming and (prior["action"] != "submit" or not outcome.order_id):
        raise HTTPException(409, "Missing entry order")
    total = Decimal(0)
    for fill in incoming.values():
        if (
            fill.order_id != outcome.order_id
            or min(Decimal(fill.price), Decimal(fill.quantity)) <= 0
        ):
            raise HTTPException(409, "Disputed deal")
        total += Decimal(fill.quantity)
    if total > Decimal(prior["quantity"]):
        raise HTTPException(409, "Excess fill quantity")
    existing = await db.execute(select(fills).filter_by(resting_command_id=command_id))
    for saved in existing.mappings():
        fill = incoming.pop(saved["deal_id"], None)
        if not fill or not matches_saved_fill(saved, fill):
            raise HTTPException(409, "Missing or disputed deal")
    return [
        dict(
            **account,
            deal_id=deal_id,
            resting_command_id=command_id,
            position_id=broker_id(fill.position_id),
            quantity=Decimal(fill.quantity),
            price=Decimal(fill.price),
            executed_at=instant(fill.time),
        )
        for deal_id, fill in incoming.items()
    ]


async def record(db, account, eligible, command_id, outcome: Outcome):
    result = await db.execute(
        select(commands)
        .filter_by(command_id=command_id)
        .where(commands.c.execution_id.in_(eligible))
        .with_for_update()
    )
    prior = result.mappings().one_or_none()
    if prior is None:
        raise HTTPException(404, "Unknown instruction")
    order_id = broker_id(outcome.order_id)
    if prior["order_id"] not in (None, order_id):
        raise HTTPException(409, "Order identity changed")
    if prior["status"] in {"cancelled", "expired", "rejected", "filled"} and outcome.status not in (
        prior["status"],
        "filled",
    ):
        raise HTTPException(409, "Terminal order changed")
    executed = decimal(outcome.executed_quantity)
    if executed is not None and (
        prior["action"] != "submit"
        or not order_id
        or not 0 < executed <= Decimal(prior["quantity"])
    ):
        raise HTTPException(409, "Invalid executed quantity")
    additions = await new_fills(db, account, prior, outcome)
    try:
        if additions:
            await db.execute(insert(fills), additions)
        await db.execute(
            update(commands)
            .filter_by(command_id=command_id)
            .values(
                status=outcome.status,
                executed_quantity=max(executed or 0, Decimal(prior["executed_quantity"] or 0))
                or None,
                order_id=order_id,
                remaining=decimal(outcome.remaining),
                reason=outcome.reason,
                consumed=prior["consumed"] or outcome.consumed,
            )
        )
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Deal already attributed") from exc


def wire(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if type(value) is int:
        return str(value)
    return value


def trade_snapshot(row):
    trade: dict = {
        "execution_id": row["execution_id"],
        "command_id": str(row["command_id"]),
        "boundary_ms": timestamp(row["boundary_at"]),
        "signal_ms": timestamp(row["signal_at"]),
        "entry": row["entry"],
        "side": row["side"],
        "quantity": wire(row["quantity"]),
        "status": row["status"],
        "fills": [],
    }
    if row["valued_at"] is not None:
        trade.update(
            equity=wire(row["equity"]),
            currency=row["currency"],
            valuation_ms=timestamp(row["valued_at"]),
        )
    for key in ("order_id", "reason", "remaining", "consumed", "oco_group", "executed_quantity"):
        if row[key] is not None:
            trade[key] = wire(row[key])
    instruction = {
        key: wire(row[key])
        for key in ("action", "target", "kind", "price", "stop", "profit")
        if row[key] is not None
    }
    if row["target_remaining"] is not None:
        instruction["remaining"] = wire(row["target_remaining"])
    if row["expires_at"] is not None:
        instruction["expiry"] = timestamp(row["expires_at"])
    trade["resting"] = instruction
    return trade


async def attach(db, saved):
    runs = {run["execution_id"]: run for bot in saved.values() for run in bot.get("history", [])}
    if not runs:
        return
    rows = await db.execute(
        select(commands)
        .where(commands.c.execution_id.in_(runs.keys()))
        .order_by(commands.c.boundary_at, commands.c.sequence)
    )
    trades = {}
    for row in rows.mappings():
        trade = trade_snapshot(row)
        trades[row["command_id"]] = trade
        runs[row["execution_id"]].setdefault("trades", []).append(trade)
    if not trades:
        return
    deals = await db.execute(
        select(fills)
        .where(fills.c.resting_command_id.in_(trades.keys()))
        .order_by(fills.c.executed_at, fills.c.deal_id)
    )
    for deal in deals.mappings():
        trade = trades[deal["resting_command_id"]]
        trade["fills"].append(
            dict(
                deal_id=str(deal["deal_id"]),
                order_id=trade["order_id"],
                position_id=str(deal["position_id"]),
                quantity=wire(deal["quantity"]),
                price=wire(deal["price"]),
                time=timestamp(deal["executed_at"]),
            )
        )
