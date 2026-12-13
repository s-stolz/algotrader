from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import (
    enrolled_account,
    get_account_id,
    get_account_service,
    get_container,
    get_readable_broker_host,
    verify_access,
)
from app.api.serialization import to_jsonable
from app.api.service_protocols import AccountServicePort
from app.domain.value_objects import AccountId
from app.infrastructure.config import BrokerHost, ServiceContainer
from app.infrastructure.demo_orders import DemoOrder, verified_route
from app.infrastructure.manual_actions import Intervention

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


@router.post("/actions")
async def intervene(
    action: Intervention,
    account_id: AccountId = Depends(get_account_id),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    if action.account_id != str(account_id):
        raise HTTPException(403, "Account mismatch")
    entry = enrolled_account(container, action.account_id, action.environment)
    broker = entry.host.broker_client
    try:
        session = broker.trading_session(int(account_id))
        account = await verify_access(entry, require_trading=True)
        return await broker.intervene(
            action,
            readback=False,
            eligible=lambda: entry.available and account.can_trade and session(),
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/actions/readback")
async def readback(
    action: Intervention,
    account_id: AccountId = Depends(get_account_id),
    host: BrokerHost = Depends(get_readable_broker_host),
) -> dict:
    if action.account_id != str(account_id):
        raise HTTPException(403, "Account mismatch")
    return await host.broker_client.intervene(action, readback=True)


VERIFIED_NETTED: frozenset[tuple[str, str]] = frozenset()


def verified_mode(command: DemoOrder, mode: str | None) -> bool:
    if command.netted:
        return mode == "netted" and (command.account_id, command.instrument_id) in VERIFIED_NETTED
    return mode == "hedged"


@router.post("/{environment}-orders")
async def demo_order(
    environment: Literal["demo", "live"],
    command: DemoOrder,
    check: bool = False,
    account_id: AccountId = Depends(get_account_id),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    if command.account_id != str(account_id):
        raise HTTPException(403, "Account mismatch")
    if command.environment != environment or not verified_route(
        environment, command.account_id, command.instrument_id, command.symbol
    ):
        raise HTTPException(403, "Unverified Bot route")
    entry = enrolled_account(container, command.account_id, environment)
    broker = entry.host.broker_client
    try:
        session = broker.trading_session(int(account_id))
        account = await verify_access(entry, require_trading=True)
        if (
            account.account_id != int(account_id)
            or account.is_live != (environment == "live")
            or not verified_mode(command, account.mode)
        ):
            raise HTTPException(403, "Verified trading account and instrument required")
        return await broker.demo_order(
            command, lambda: entry.available and account.can_trade and session(), check
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{environment}/{account_id}")
async def selected_snapshot(
    environment: str,
    account_id: str,
    history_from: int | None = None,
    container: ServiceContainer = Depends(get_container),
) -> dict[str, Any]:
    entry = container.accounts.get(account_id)
    if entry is None or entry.environment != environment:
        raise HTTPException(403, "Account unauthorized")
    if not entry.available:
        if entry.lifecycle.health_component()["status"] != "up":
            raise HTTPException(403, "Renew account authorization")
        raise HTTPException(503, "Broker disconnected")
    try:
        return await entry.host.broker_client.account_snapshot(int(account_id), history_from)
    except PermissionError as exc:
        raise HTTPException(403, "Account unauthorized") from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(503, "Broker disconnected") from exc
