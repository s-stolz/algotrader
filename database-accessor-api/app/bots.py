"""Store resolved execution inputs. Only the name is mutable."""

from time import time_ns
from typing import Annotated, Literal
from uuid import UUID

from app import bot_trades
from app.database import get_db
from app.models import json_document, metadata
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
        .order_by(executions.c.sequence.desc())
    )
    for row in history.mappings():
        if row["bot_id"] in saved:
            saved[row["bot_id"]].setdefault("history", []).append(
                {column.name: row[column.name] for column in history_columns}
            )
    await bot_trades.attach_trades(db, saved)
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
    Column("sequence", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("execution_id", String(36), nullable=False, unique=True),
    Column("bot_id", BigInteger, ForeignKey("bots.id"), nullable=False),
    Column("environment", String, nullable=False),
    Column("account_id", BigInteger, nullable=False),
    Column("instrument_id", BigInteger, nullable=False),
    Column("started_ms", BigInteger, nullable=False),
    Column("start_reason", String, nullable=False),
    Column("ended_ms", BigInteger),
    Column("end_reason", String),
)
running = executions.c.ended_ms.is_(None)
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
    executions.c.execution_id,
    executions.c.started_ms,
    executions.c.start_reason,
    executions.c.ended_ms,
    executions.c.end_reason,
)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_id: UUID


class Stop(Confirmation):
    reason: Literal["Stopped by user", "Service shutdown", "Service restart"] = "Stopped by user"


async def read_execution(db: Database, scope: dict):
    result = await db.execute(select(*history_columns).filter_by(**scope))
    return result.mappings().one_or_none()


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
    scope = dict(**account, bot_id=bot_id, execution_id=str(request.execution_id))
    try:
        result = await db.execute(
            insert(executions)
            .values(
                **scope,
                instrument_id=instrument_id,
                started_ms=time_ns() // 1_000_000,
                start_reason="Confirmed Start",
            )
            .returning(*history_columns)
        )
        saved = result.mappings().one()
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
        execution_id=str(request.execution_id),
    )
    await db.execute(
        update(executions)
        .filter_by(**scope)
        .where(running)
        .values(ended_ms=time_ns() // 1_000_000, end_reason=request.reason)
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
            execution_id=str(command.execution_id),
        )
        .where(running, executions.c.started_ms < command.boundary_ms)
        .with_for_update()
    )
    if not run.first():
        raise HTTPException(409, "Execution no longer eligible")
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
