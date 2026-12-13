"""One durable admission per manual command and unresolved account row."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from app.bots import hold_order, hold_position
from app.database import get_db
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/manual-actions")
Identity = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
Units = Annotated[str, Field(pattern=r"^[0-9]{1,17}(\.[0-9]{1,2})?$")]


class Intent(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")
    command_id: UUID
    environment: Literal["demo", "live"]
    account_id: Identity
    instrument_id: Identity
    action: Literal["close", "cancel"]
    target_id: Identity
    side: Literal["BUY", "SELL"]
    remaining: Units
    quantity: Units | None


class Outcome(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")
    status: Literal["pending", "unknown", "confirmed", "rejected"]
    order_id: Identity | None = None
    reason: str | None = None


def encode(row) -> dict:
    return {
        to_camel(key): str(value) if value is not None else None
        for key, value in row.items()
        if key != "created_at" and (value is not None or key == "quantity")
    }


@router.get("")
async def unresolved(
    environment: str, account_id: str = Query(alias="accountId"), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    rows = await db.execute(
        text("""
        SELECT * FROM manual_actions WHERE environment = :environment AND account_id = :account
        AND status IN ('pending', 'unknown') ORDER BY created_at
    """),
        dict(environment=environment, account=int(account_id)),
    )
    return [encode(row) for row in rows.mappings()]


@router.get("/cancellations")
async def cancellation_targets(
    environment: str, account_id: str = Query(alias="accountId"), db: AsyncSession = Depends(get_db)
) -> list[str]:
    # The runtime binds the verified order before dispatch. Older confirmed
    # cancellations may have reached readback without an acknowledgement.
    targets = await db.execute(
        text("""
        SELECT DISTINCT target_id FROM manual_actions
        WHERE environment = :environment AND account_id = :account
        AND action = 'cancel' AND (order_id = target_id OR status = 'confirmed')
    """),
        dict(environment=environment, account=int(account_id)),
    )
    return [str(target) for target in targets.scalars()]


@router.get("/{command_id}")
async def get_action(command_id: UUID, db: AsyncSession = Depends(get_db)) -> dict:
    result = await db.execute(
        text("SELECT * FROM manual_actions WHERE command_id = :id"), {"id": command_id}
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(404, "Unknown action")
    return encode(row)


@router.post("")
async def admit(intent: Intent, response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    params = intent.model_dump()
    for key in ("account_id", "instrument_id", "target_id"):
        params[key] = int(params[key])
    params["remaining"] = Decimal(intent.remaining)
    params["quantity"] = Decimal(intent.quantity) if intent.quantity else None
    if (
        params["remaining"] <= 0
        or (intent.action == "close" and not 0 < (params["quantity"] or 0) <= params["remaining"])
        or (intent.action == "cancel" and intent.quantity is not None)
    ):
        raise HTTPException(422, "Invalid action quantity")
    if intent.action == "close":
        await hold_position(db, intent.environment, params["account_id"], params["target_id"])
    else:
        await hold_order(
            db, intent.environment, params["account_id"], params["target_id"], manual=True
        )
    result = await db.execute(
        text("""
        INSERT INTO manual_actions
            (command_id, environment, account_id, instrument_id, action,
             target_id, side, remaining, quantity)
        VALUES (:command_id, :environment, :account_id, :instrument_id, :action,
                :target_id, :side, :remaining, :quantity)
        ON CONFLICT DO NOTHING RETURNING *
    """),
        params,
    )
    row = result.mappings().first()
    if row:
        await db.commit()
        response.status_code = 201
        return encode(row)
    result = await db.execute(
        text("SELECT * FROM manual_actions WHERE command_id = :id"), {"id": intent.command_id}
    )
    existing = result.mappings().first()
    if not existing or any(existing[key] != value for key, value in params.items()):
        raise HTTPException(409, "Another action is unresolved or the command ID was reused.")
    return encode(existing)


@router.patch("/{command_id}")
async def record(command_id: UUID, outcome: Outcome, db: AsyncSession = Depends(get_db)) -> dict:
    await db.execute(
        text("""
        UPDATE manual_actions
        SET status = :status, reason = :reason, order_id = COALESCE(order_id, :order_id)
        WHERE command_id = :id AND status IN ('pending', 'unknown')
    """),
        dict(
            id=command_id,
            status=outcome.status,
            reason=outcome.reason,
            order_id=int(outcome.order_id) if outcome.order_id else None,
        ),
    )
    await db.commit()
    return await get_action(command_id, db)
