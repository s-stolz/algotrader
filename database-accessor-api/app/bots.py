"""Store resolved execution inputs. Only the name is mutable."""

from typing import Annotated, Literal

from app.database import get_db
from app.models import json_document, metadata
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, Column, Integer, String, Table, insert, select, update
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
    return [snapshot(row) for row in rows.mappings()]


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
