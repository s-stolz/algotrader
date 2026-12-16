from fastapi import Depends, Header, HTTPException, Request

from app.application.services import (
    AccountService,
    MarketDataService,
    OrderService,
    PositionService,
)
from app.domain.models import Account
from app.domain.value_objects import AccountId
from app.infrastructure.config import BrokerHost, EnrolledAccount, ServiceContainer


def get_account_id(
    x_account_id: str | None = Header(default=None, alias="X-Account-Id"),
) -> AccountId:
    """Extract and validate X-Account-Id header."""
    if x_account_id is None:
        raise HTTPException(
            status_code=400,
            detail="X-Account-Id header is required",
        )
    try:
        return AccountId(int(x_account_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="X-Account-Id must be a valid integer",
        ) from exc


def get_container(request: Request) -> ServiceContainer:
    container: ServiceContainer = request.app.state.container
    return container


def get_account_service(container: ServiceContainer = Depends(get_container)) -> AccountService:
    return container.account_service


def account_unavailable() -> HTTPException:
    return HTTPException(
        503, "Broker account unavailable", headers={"X-Broker-Dispatch": "not-sent"}
    )


async def get_broker_host(
    request: Request, container: ServiceContainer = Depends(get_container)
) -> BrokerHost:
    return await resolve_broker_host(
        request, container, require_trading=request.method not in {"GET", "HEAD"}
    )


async def get_readable_broker_host(
    request: Request, container: ServiceContainer = Depends(get_container)
) -> BrokerHost:
    return await resolve_broker_host(request, container, require_trading=False)


async def resolve_broker_host(
    request: Request, container: ServiceContainer, *, require_trading: bool
) -> BrokerHost:
    if request.url.path.startswith("/setup/"):
        selected = request.query_params.get("account_id", container.credentials.account_id)
    else:
        selected = request.headers.get("X-Account-Id", "")
    entry = enrolled_account(container, selected, request.headers.get("X-Broker-Environment"))
    if request.method not in {"GET", "HEAD"}:
        await verify_access(entry, require_trading=require_trading)
    return entry.host


def enrolled_account(
    container: ServiceContainer, selected: str, expected: str | None = None
) -> EnrolledAccount:
    entry = container.accounts.get(selected)
    if entry is None or (expected is not None and expected != entry.environment):
        raise HTTPException(403, "Broker account is not enrolled")
    if not entry.available:
        raise account_unavailable()
    return entry


async def verify_access(entry: EnrolledAccount, *, require_trading: bool) -> Account:
    account = await entry.read()
    if account is None:
        raise account_unavailable()
    if require_trading and not account.can_trade:
        raise HTTPException(403, "Account has monitoring access only")
    return account


def get_order_service(host: BrokerHost = Depends(get_broker_host)) -> OrderService:
    return host.order_service


def get_position_service(host: BrokerHost = Depends(get_broker_host)) -> PositionService:
    return host.position_service


def get_market_data_service(host: BrokerHost = Depends(get_broker_host)) -> MarketDataService:
    return host.market_data_service
