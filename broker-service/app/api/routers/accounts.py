from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_account_service
from app.api.serialization import to_jsonable
from app.api.service_protocols import AccountServicePort

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.get("/")
async def list_accounts(
    service: AccountServicePort = Depends(get_account_service),
) -> list[dict[str, Any]]:
    return to_jsonable(await service.list_accounts())


@router.get("/configured")
async def configured_snapshot(
    history_from: int | None = None,
    service: AccountServicePort = Depends(get_account_service),
) -> dict[str, Any]:
    try:
        return await service.configured_snapshot(history_from)
    except PermissionError as exc:
        raise HTTPException(403, "Account unauthorized") from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(503, "Broker disconnected") from exc
