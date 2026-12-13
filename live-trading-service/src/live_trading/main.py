"""Account and Bot workspace served independently of backtests and charts."""

import asyncio
import os
from contextlib import asynccontextmanager
from functools import partial
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel
from redis.asyncio import Redis

from live_trading.accounts.manual_actions import ManualActions
from live_trading.accounts.workspace import ContinuityError, Supervisor
from live_trading.bots.bots import BotDirectory, bot_router
from live_trading.execution.executions import Executions
from live_trading.recovery.command_recovery import recover_account
from live_trading.recovery.resting_recovery import resume_observation


class Activity(BaseModel):
    model_config = ConfigDict(strict=True, alias_generator=to_camel)
    id: str
    instrument_id: str
    symbol: str
    side: str
    quantity: str
    price: str | None
    time: int | None


class Position(Activity):
    stop_loss: str | None = None
    take_profit: str | None = None


class Snapshot(BaseModel):
    model_config = ConfigDict(strict=True, alias_generator=to_camel)
    account_id: str
    broker: str
    permission: Literal["Trading", "Monitoring only"]
    environment: Literal["demo", "live"]
    mode: str
    currency: str | None
    time: int
    stale: bool = False
    balance: str
    equity: str
    unrealized: str
    used_margin: str | None
    free_margin: str | None
    positions: list[Position]
    orders: list[Activity]
    deals: list[Activity]
    more_deals: bool
    actions: list[dict] = []
    cursor: str | None = None


class BrokerOrder(Activity):
    client_order_id: str | None = None


class BrokerDeal(BrokerOrder):
    order_id: str | None = None
    position_id: str | None = None
    protection_exit: Literal["1"] | None = None


class BrokerSnapshot(Snapshot):
    orders: list[BrokerOrder]
    deals: list[BrokerDeal]
    order_history: list[dict] = []
    protections: dict[str, dict] = {}
    valuation: dict | None = None
    history_from: int
    session: str
    symbols: dict[str, str]
    balance_version: int
    position_updates: dict[str, int] = {}
    order_updates: dict[str, int] = {}


async def recover_snapshot(
    client: httpx.AsyncClient, result: httpx.Response, supervisor: Supervisor
) -> BrokerSnapshot:
    snapshot = BrokerSnapshot.model_validate_json(result.content)
    boundary = supervisor.history_boundary(snapshot.environment, snapshot.account_id)
    if boundary is None or snapshot.history_from <= boundary:
        return snapshot
    result = await client.get(result.request.url.path, params={"history_from": boundary})
    if result.status_code in (401, 403):
        raise HTTPException(403, "Unauthorized")
    result.raise_for_status()
    recovered = BrokerSnapshot.model_validate_json(result.content)
    if (recovered.environment, recovered.account_id) != (snapshot.environment, snapshot.account_id):
        raise ContinuityError
    return recovered


def snapshot_path(environment: str | None, account_id: str | None) -> str:
    if environment is None and account_id is None:
        return "/accounts/configured"
    if not environment or not account_id or not account_id.isascii() or not account_id.isdecimal():
        raise HTTPException(422, "Expected account and environment")
    return f"/accounts/{environment}/{account_id}"


async def baseline(
    broker_url: str, transport: httpx.AsyncBaseTransport | None, supervisor: Supervisor, route: str
) -> dict:
    async with httpx.AsyncClient(base_url=broker_url, transport=transport, timeout=45) as client:
        result = await client.get(snapshot_path(*route.split(":", 1)))
        result.raise_for_status()
        snapshot = await recover_snapshot(client, result, supervisor)
        if not snapshot.cursor or f"{snapshot.environment}:{snapshot.account_id}" != route:
            raise ContinuityError
        return snapshot.model_dump(by_alias=True)


def configure_baseline(
    broker_url: str, transport: httpx.AsyncBaseTransport | None, supervisor: Supervisor | None
) -> None:
    if supervisor:
        supervisor.baseline = partial(baseline, broker_url, transport, supervisor)


def install_actions(
    app: FastAPI,
    broker_url: str,
    accessor_url: str | None,
    transport: httpx.AsyncBaseTransport | None,
    supervisor: Supervisor | None,
) -> ManualActions | None:
    if not supervisor or not accessor_url:
        return None
    actions = ManualActions(broker_url, accessor_url, transport, supervisor)
    app.post("/actions")(actions.submit)
    app.get("/actions/{command_id}")(actions.check)
    return actions


async def workspace_snapshot(
    client: httpx.AsyncClient,
    result: httpx.Response,
    supervisor: Supervisor,
    actions: ManualActions | None,
    refresh: bool,
) -> Snapshot:
    snapshot = await recover_snapshot(client, result, supervisor)
    if not snapshot.cursor:
        raise ContinuityError
    joined = await supervisor.join(snapshot.model_dump(by_alias=True), refresh)
    if actions:
        joined["actions"] = await actions.unresolved(
            client, snapshot.environment, snapshot.account_id
        )
    return Snapshot.model_validate(joined)


async def recovery_snapshot(
    directory, supervisor, environment, account_id, boundary, *, restore_cancels=False
):
    assert supervisor
    targets = ()
    if restore_cancels:
        targets = await directory.request(
            "GET",
            directory.database_url + "/manual-actions/cancellations",
            params={"environment": environment, "accountId": account_id},
        )
    data = await directory.request(
        "GET",
        directory.broker_url + snapshot_path(environment, account_id),
        params={"history_from": boundary},
    )
    snapshot = BrokerSnapshot.model_validate(data)
    if (
        (snapshot.environment, snapshot.account_id) != (environment, account_id)
        or not snapshot.cursor
        or snapshot.history_from > boundary
    ):
        raise ContinuityError
    return await supervisor.join(
        snapshot.model_dump(by_alias=True), refresh=True, manual_cancels=tuple(targets)
    )


@asynccontextmanager
async def lifespan(directory, supervisor, executions, app):
    recovery = []
    if supervisor:
        accounts = await directory.request("POST", directory.database_url + "/bot-recovery")

        async def reconcile(environment, account_id):
            with supervisor.hold(environment, account_id):
                await recover_account(
                    directory,
                    supervisor,
                    partial(recovery_snapshot, directory, supervisor),
                    environment,
                    account_id,
                    executions.local_runs,
                    observe_resting=resume_observation,
                )

        recovery = [asyncio.create_task(reconcile(**account)) for account in accounts]
    try:
        yield
    finally:
        for task in recovery:
            task.cancel()
        await asyncio.gather(*recovery, return_exceptions=True)
        await executions.close(directory)
        if supervisor:
            await supervisor.close()


def create_app(
    broker_url: str,
    transport: httpx.AsyncBaseTransport | None = None,
    supervisor: Supervisor | None = None,
    database_url: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifecycle(app):
        async with lifespan(directory, supervisor, executions, app):
            yield

    app = FastAPI(title="Live Trading Service", lifespan=lifecycle)

    configure_baseline(broker_url, transport, supervisor)

    actions = install_actions(app, broker_url, database_url, transport, supervisor)
    database_url = database_url or "http://database-accessor-api:8080"
    directory = BotDirectory(broker_url, database_url, transport)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/account", response_model_exclude_unset=True)
    async def account(
        response: Response,
        refresh: bool = False,
        environment: Literal["demo", "live"] | None = None,
        account_id: str | None = None,
    ) -> Snapshot:
        path = snapshot_path(environment, account_id)
        response.headers["Cache-Control"] = "no-store"
        try:
            async with httpx.AsyncClient(
                base_url=broker_url, transport=transport, timeout=45
            ) as client:
                result = await client.get(path)
                if result.status_code in (401, 403):
                    raise HTTPException(403, "Unauthorized")
                result.raise_for_status()
                identity = Snapshot.model_validate_json(result.content)
                if account_id and (identity.environment, identity.account_id) != (
                    environment,
                    account_id,
                ):
                    raise ContinuityError
                if supervisor:
                    return await workspace_snapshot(client, result, supervisor, actions, refresh)
                return identity
        except (httpx.HTTPError, ValidationError, ContinuityError, TimeoutError) as exc:
            raise HTTPException(503, "Broker disconnected") from exc

    async def trading_account(environment, account_id, refresh=False):
        snapshot = await account(
            Response(), refresh=refresh, environment=environment, account_id=account_id
        )
        return snapshot.model_dump(by_alias=True)

    executions = Executions(supervisor, trading_account)
    app.include_router(bot_router(directory, executions))
    return app


def configured_app() -> FastAPI:
    def connect(name: str):
        return Redis.from_url(
            os.environ[name],
            decode_responses=True,
            protocol=2,
            socket_connect_timeout=3,
            socket_timeout=5,
        )

    supervisor = Supervisor(
        connect("BROKER_REDIS_URL"),
        connect("REDIS_URL"),
        max(1, int(os.getenv("WORKSPACE_STREAM_MAXLEN", "1000"))),
    )
    return create_app(
        os.environ["BROKER_SERVICE_BASE_URL"],
        supervisor=supervisor,
        database_url=os.environ["DATABASE_ACCESSOR_API_BASE_URL"],
    )
