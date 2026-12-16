"""Store resolved execution inputs. Only the name is mutable."""

from time import time_ns
from typing import Annotated, Literal
from uuid import UUID

from app import bot_trades, resting_commands
from app.database import get_db
from app.models import json_document, metadata
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Uuid,
    case,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

recovery_router = APIRouter()
router = APIRouter(prefix="/bots/{environment}/{account_id}")
bots = Table(
    "bots",
    metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("environment", String, nullable=False),
    Column("account_id", BigInteger, nullable=False),
    Column("instrument_id", BigInteger, nullable=False),
    Column("name", String(128), nullable=False),
    Column("configuration", json_document, nullable=False),
)
Environment = Literal["demo", "live"]
AccountId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Database = Annotated[AsyncSession, Depends(get_db)]


class BotName(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=128)


class BotCreate(BotName):
    instrument_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    configuration: dict


def snapshot(row):
    return {**row, "account_id": str(row["account_id"]), "instrument_id": str(row["instrument_id"])}


@router.get("")
async def list_bots(environment: Environment, account_id: AccountId, db: Database):
    rows = await db.execute(
        select(bots).filter_by(environment=environment, account_id=account_id).order_by(bots.c.id)
    )
    saved = {row["id"]: snapshot(row) for row in rows.mappings()}
    history = await db.execute(
        select(executions.c.bot_id, *history_columns)
        .filter_by(environment=environment, account_id=account_id)
        .order_by(executions.c.execution_id.desc())
    )
    for row in history.mappings():
        if row["bot_id"] in saved:
            saved[row["bot_id"]].setdefault("history", []).append(history_item(row))
    await bot_trades.attach_trades(db, saved)
    await resting_commands.attach(db, saved)
    return list(saved.values())


@router.post("")
async def create_bot(
    environment: Environment, account_id: AccountId, draft: BotCreate, db: Database
):
    if int(draft.instrument_id) >= 2**63:
        raise HTTPException(422, "Invalid broker instrument")
    result = await db.execute(
        insert(bots)
        .values(
            environment=environment,
            account_id=account_id,
            name=draft.name,
            instrument_id=int(draft.instrument_id),
            configuration=draft.configuration,
        )
        .returning(bots)
    )
    saved = snapshot(result.mappings().one())
    await db.commit()
    return saved


@router.patch("/{bot_id}")
async def rename_bot(
    environment: Environment, account_id: AccountId, bot_id: int, change: BotName, db: Database
):
    result = await db.execute(
        update(bots)
        .filter_by(environment=environment, account_id=account_id, id=bot_id)
        .values(name=change.name)
        .returning(bots)
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Bot not found")
    await db.commit()
    return snapshot(row)


executions = Table(
    "bot_executions",
    metadata,
    Column("execution_id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("request_id", Uuid, nullable=False, unique=True),
    Column("bot_id", BigInteger, ForeignKey("bots.id"), nullable=False),
    Column("environment", String, nullable=False),
    Column("account_id", BigInteger, nullable=False),
    Column("instrument_id", BigInteger, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("start_reason", String, nullable=False),
    Column("ended_at", DateTime(timezone=True)),
    Column("end_reason", String),
    Column("retain_entries", Boolean, nullable=False, server_default=text("false")),
)
running = executions.c.ended_at.is_(None)
Index(
    "running_pair",
    executions.c.environment,
    executions.c.account_id,
    executions.c.instrument_id,
    unique=True,
    postgresql_where=running,
    sqlite_where=running,
)
history_columns = (
    executions.c.request_id,
    executions.c.execution_id,
    executions.c.started_at,
    executions.c.start_reason,
    executions.c.ended_at,
    executions.c.end_reason,
    executions.c.retain_entries,
)


def history_item(row):
    result = {column.name: row[column.name] for column in history_columns}
    result["started_ms"] = bot_trades.timestamp(result.pop("started_at"))
    ended = result.pop("ended_at")
    result["ended_ms"] = bot_trades.timestamp(ended) if ended is not None else None
    return result


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class Stop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_id: bot_trades.ExecutionId
    retain_entries: bool = False
    reason: Literal["Stopped by user", "Service shutdown", "Service restart"] = "Stopped by user"


async def read_execution(db: Database, scope: dict):
    result = await db.execute(select(*history_columns).filter_by(**scope))
    row = result.mappings().one_or_none()
    return history_item(row) if row is not None else None


def command_accounts(*, include_corrections=False):
    commands = bot_trades.commands
    status = commands.c.status
    eligible = status.not_in(("filled", "partially filled", "rejected", "cancelled"))
    if include_corrections:
        eligible |= status.in_(("partially filled", "rejected")) & commands.c.order_id.is_not(None)
    return (
        select(executions.c.environment, executions.c.account_id)
        .join(commands, executions.c.execution_id == commands.c.execution_id)
        .where(eligible)
        .distinct()
    )


async def hold_position(db: AsyncSession, environment, account_id, position_id, command_id=None):
    # Both admission paths must see the previous writer's commit, even for the first
    # close of an external position where there is no existing row to lock.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:position, 0))"),
        dict(position=f"close:{environment}:{account_id}:{position_id}"),
    )
    pending = command_accounts().where(
        executions.c.environment == environment,
        executions.c.account_id == account_id,
        bot_trades.commands.c.close_id == position_id,
    )
    if command_id is not None:
        pending = pending.where(bot_trades.commands.c.command_id != command_id)
        manual = await db.execute(
            text("""
            SELECT 1 FROM manual_actions WHERE environment = :environment
            AND account_id = :account AND action = 'close' AND target_id = :position
            AND status IN ('pending', 'unknown')
            """),
            dict(environment=environment, account=account_id, position=position_id),
        )
        if manual.first():
            raise HTTPException(409, "Waiting for a manual close on this position.")
    if (await db.execute(pending)).first():
        raise HTTPException(409, "Waiting for a Bot close on this position.")


async def hold_order(db, environment, account_id, target, *, manual=False):
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:order_key, 0))"),
        dict(order_key=f"cancel:{environment}:{account_id}:{target}"),
    )
    pending = await db.execute(
        text("""
            SELECT 1 FROM resting_commands AS c
            JOIN bot_executions AS e ON c.execution_id = e.execution_id
            WHERE e.environment = :environment AND e.account_id = :account
            AND c.action = 'cancel' AND c.target = :target
            AND c.status IN ('reserved', 'pending', 'unknown')
        """),
        dict(environment=environment, account=account_id, target=target),
    )
    if pending.first():
        raise HTTPException(409, "Waiting for a Bot cancellation on this order.")
    if not manual:
        actions = await db.execute(
            text("""
                SELECT 1 FROM manual_actions WHERE environment = :environment
                AND account_id = :account AND action = 'cancel' AND target_id = :target
                AND status IN ('pending', 'unknown')
            """),
            dict(environment=environment, account=account_id, target=target),
        )
        if actions.first():
            raise HTTPException(409, "Waiting for a manual cancellation on this order.")


@recovery_router.post("/bot-recovery")
async def recover_executions(db: Database):
    # The single live trading process calls this before accepting Starts.
    await db.execute(
        update(executions)
        .where(running)
        .values(ended_at=bot_trades.instant(time_ns() // 1_000_000), end_reason="Service restart")
    )
    # Even terminal entries may still be missing late broker deals.
    resting = resting_commands.commands
    # Only unsent cancellations retain dispatch authority after restart.
    await db.execute(
        update(resting)
        .where(resting.c.status == "reserved", resting.c.action != "cancel")
        .values(
            status=case(
                ((resting.c.action == "submit") & resting.c.oco_group.is_not(None), "cancelled"),
                else_="rejected",
            ),
            reason="Service restarted before dispatch",
        )
    )
    resting_accounts = (
        select(executions.c.environment, executions.c.account_id)
        .join(resting, executions.c.execution_id == resting.c.execution_id)
        .where(resting.c.action == "submit")
    )
    accounts = await db.execute(command_accounts(include_corrections=True).union(resting_accounts))
    await db.commit()
    return [dict(environment=env, account_id=str(identity)) for env, identity in accounts]


@router.post("/{bot_id}/start")
async def start_bot(
    environment: Environment,
    account_id: AccountId,
    bot_id: int,
    request: Confirmation,
    db: Database,
):
    account = dict(environment=environment, account_id=account_id)
    instrument = await db.execute(select(bots.c.instrument_id).filter_by(**account, id=bot_id))
    instrument_id = instrument.scalar_one_or_none()
    if instrument_id is None:
        raise HTTPException(404, "Bot not found")
    scope = dict(**account, bot_id=bot_id, request_id=request.request_id)
    try:
        result = await db.execute(
            insert(executions)
            .values(
                **scope,
                instrument_id=instrument_id,
                started_at=bot_trades.instant(time_ns() // 1_000_000),
                start_reason="Confirmed Start",
            )
            .returning(*history_columns)
        )
        saved = history_item(result.mappings().one())
        pending = await db.execute(
            command_accounts().where(
                executions.c.environment == environment,
                executions.c.account_id == account_id,
                executions.c.instrument_id == instrument_id,
            )
        )
        if pending.first():
            await db.rollback()
            raise HTTPException(409, "Waiting for broker confirmation on this instrument.")
        await db.commit()
        return saved
    except IntegrityError as exc:
        await db.rollback()
        previous = await read_execution(db, scope)
        if previous is not None:
            return previous
        raise HTTPException(409, "Another Bot is running on this instrument.") from exc


@router.post("/{bot_id}/stop")
async def stop_bot(
    environment: Environment, account_id: AccountId, bot_id: int, request: Stop, db: Database
):
    scope = dict(
        environment=environment,
        account_id=account_id,
        bot_id=bot_id,
        execution_id=request.execution_id,
    )
    await db.execute(
        update(executions)
        .filter_by(**scope)
        .where(running)
        .values(
            ended_at=bot_trades.instant(time_ns() // 1_000_000),
            end_reason=request.reason,
            retain_entries=request.retain_entries,
        )
    )
    saved = await read_execution(db, scope)
    if saved is None:
        raise HTTPException(404, "Execution not found")
    await db.commit()
    return saved


@router.post("/{bot_id}/commands")
async def reserve_command(
    environment: Environment,
    account_id: AccountId,
    bot_id: int,
    command: bot_trades.Command,
    db: Database,
):
    run = await db.execute(
        select(executions)
        .filter_by(
            environment=environment,
            account_id=account_id,
            bot_id=bot_id,
            execution_id=command.execution_id,
        )
        .where(running, executions.c.started_at < bot_trades.instant(command.boundary_ms))
        .with_for_update()
    )
    if not run.first():
        raise HTTPException(409, "Execution no longer eligible")
    if command.close_id:
        await hold_position(db, environment, account_id, int(command.close_id), command.command_id)
    await bot_trades.reserve(db, command)
    return {"status": "pending"}


@router.patch("/{bot_id}/commands/{command_id}")
async def record_outcome(
    environment: Environment,
    account_id: AccountId,
    bot_id: int,
    command_id: UUID,
    outcome: bot_trades.Outcome,
    db: Database,
):
    account = dict(environment=environment, account_id=account_id)
    eligible = select(executions.c.execution_id).filter_by(**account, bot_id=bot_id)
    return await bot_trades.record(db, account, eligible, command_id, outcome)


@router.post("/{bot_id}/resting")
async def reserve_resting(
    environment: Environment,
    account_id: AccountId,
    bot_id: int,
    command: resting_commands.Intent,
    db: Database,
):
    scope = dict(
        environment=environment,
        account_id=account_id,
        bot_id=bot_id,
        execution_id=command.execution_id,
    )
    query = (
        select(executions)
        .filter_by(**scope)
        .where(executions.c.started_at < bot_trades.instant(command.signal_ms))
    )
    if command.resting.action != "cancel":
        query = query.where(running)
    run = (await db.execute(query.with_for_update())).mappings().first()
    if not run:
        raise HTTPException(409, "Execution no longer eligible")
    if command.resting.action == "cancel":
        target = resting_commands.broker_id(command.resting.target)
        if not target:
            raise HTTPException(409, "Entry cancellation unavailable")
        original = await db.execute(
            select(resting_commands.commands).filter_by(
                execution_id=command.execution_id,
                action="submit",
                order_id=target,
                entry=command.entry,
                side=command.side,
            )
        )
        entry = original.mappings().first()
        if not entry:
            raise HTTPException(409, "Order does not belong to this execution")
        if run["retain_entries"] and not await resting_commands.cancellation_required(db, entry):
            raise HTTPException(409, "Entry retained after Stop")
        await hold_order(db, environment, account_id, target)
    return dict(status=await resting_commands.reserve(db, command))


@router.patch("/{bot_id}/resting/{command_id}")
async def record_resting(
    environment: Environment,
    account_id: AccountId,
    bot_id: int,
    command_id: UUID,
    outcome: resting_commands.Outcome,
    db: Database,
):
    account = dict(environment=environment, account_id=account_id)
    eligible = select(executions.c.execution_id).filter_by(**account, bot_id=bot_id)
    await resting_commands.record(db, account, eligible, command_id, outcome)
    return dict(status=outcome.status)
