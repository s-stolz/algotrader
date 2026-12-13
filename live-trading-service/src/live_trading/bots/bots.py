"""Account-scoped setup and persistence. Creation has no broker command path."""

import asyncio
from contextlib import nullcontext
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from strategies.registry import StrategyVersionUnavailableError

from live_trading.bots.bot_configuration import BotName, Draft
from live_trading.bots.candle_feed import validate_inputs
from live_trading.bots.strategy_catalog import strategy_catalog
from live_trading.execution.demo_execution import CloseDeferred
from live_trading.execution.executions import (
    Confirmation,
    Executions,
    StopConfirmation,
    describe_demo,
)

AccountId = Annotated[str, Path(pattern=r"^[1-9][0-9]{0,18}$")]
Environment = Literal["demo", "live"]


def demo_order_not_sent(response: httpx.Response) -> bool:
    # Access and preflight checks fail before submission. Broker rejections
    # are order outcomes in successful HTTP responses.
    return response.status_code in {403, 409, 422} or (
        response.status_code == 503 and response.headers.get("X-Broker-Dispatch") == "not-sent"
    )


class BotDirectory:
    def __init__(
        self, broker_url: str, database_url: str, transport: httpx.AsyncBaseTransport | None
    ):
        self.broker_url = broker_url
        self.database_url = database_url
        self.transport = transport

    async def request(self, method: str, url: str, **kwargs):
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=45) as client:
                response = await client.request(method, url, **kwargs)
                if response.status_code == 404:
                    raise HTTPException(404, "Bot or broker instrument unavailable")
                if url in (
                    f"{self.broker_url}/accounts/demo-orders",
                    f"{self.broker_url}/accounts/live-orders",
                ) and demo_order_not_sent(response):
                    detail = response.json()["detail"]
                    if kwargs["json"].get("close_id") and response.status_code != 422:
                        raise CloseDeferred(409, detail)
                    raise HTTPException(409, detail if isinstance(detail, str) else "Invalid order")
                if response.status_code == 409:
                    raise HTTPException(409, response.json()["detail"])
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "Bot service dependency unavailable") from exc

    async def accounts(self):
        connections = await self.request("GET", f"{self.broker_url}/connections")
        return [
            {key: item[key] for key in ("environment", "account_id", "broker_name", "mode")}
            for item in connections
            if item["ready"]
        ]

    async def authorize(self, environment: Environment, account_id: AccountId):
        account = await self.request(
            "GET", f"{self.broker_url}/connection", params={"account_id": account_id}
        )
        if (account.get("environment"), account.get("account_id")) != (environment, account_id):
            raise HTTPException(403, "Trading Account unavailable")
        return f"{self.database_url}/bots/{environment}/{account_id}"

    async def instruments(self, account_id: AccountId):
        rows = await self.request(
            "GET", f"{self.broker_url}/symbols/", headers={"X-Account-Id": account_id}
        )
        return [
            {"id": str(row["symbolId"]), "symbol": row["symbolName"]}
            for row in rows
            if row.get("enabled") is not False
        ]

    async def preview(self, draft: Draft, account_id: AccountId, environment: Environment):
        available = await self.instruments(account_id)
        for instrument in available:
            if instrument["id"] == draft.instrument_id:
                try:
                    preview = await asyncio.to_thread(draft.resolve, instrument["symbol"])
                    await validate_inputs(
                        self,
                        dict(environment=environment, accountId=account_id),
                        available,
                        preview["configuration"]["inputs"],
                    )
                    return preview
                except StrategyVersionUnavailableError as exc:
                    raise HTTPException(422, "Choose an active strategy version.") from exc
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
        raise HTTPException(422, "Choose an available broker instrument.")


def bot_router(directory: BotDirectory, executions: Executions):
    router = APIRouter(prefix="/bots")
    scope = "/{environment}/{account_id}"

    router.get(scope + "/instruments", dependencies=[Depends(directory.authorize)])(
        directory.instruments
    )

    @router.post(scope + "/preview", dependencies=[Depends(directory.authorize)])
    async def preview(draft: Draft, account_id: AccountId, environment: Environment):
        bot = await directory.preview(draft, account_id, environment)
        bot["environment"] = environment
        bot["account_id"] = account_id
        describe_demo(bot)
        return bot

    @router.get("/catalog")
    async def catalog():
        return {
            "accounts": await directory.accounts(),
            "strategies": await asyncio.to_thread(strategy_catalog),
        }

    @router.post(scope)
    async def create(
        draft: Draft,
        account_id: AccountId,
        environment: Environment,
        url: str = Depends(directory.authorize),
    ):
        bot = await directory.preview(draft, account_id, environment)
        if set(bot.pop("required_inputs")) != draft.inputs.keys():
            raise HTTPException(422, "Choose each additional Broker Market.")
        saved = await directory.request("POST", url, json=bot)
        return executions.describe([saved])[0]

    @router.get(scope)
    async def list_bots(url: str = Depends(directory.authorize)):
        return executions.describe(await directory.request("GET", url))

    @router.post(scope + "/{bot_id}/start")
    async def start(
        environment: Environment,
        account_id: AccountId,
        bot_id: int,
        request: Confirmation,
        url: str = Depends(directory.authorize),
    ):
        supervisor = executions.supervisor
        with supervisor.hold(environment, account_id) if supervisor else nullcontext():
            return await executions.start(
                directory, url, bot_id, request.model_dump(mode="json"), environment, account_id
            )

    @router.post(scope + "/{bot_id}/stop")
    async def stop(
        environment: Environment, account_id: AccountId, bot_id: int, request: StopConfirmation
    ):
        path = f"{directory.database_url}/bots/{environment}/{account_id}/{bot_id}"
        return await executions.stop(directory, path, request.model_dump(mode="json"))

    @router.patch(scope + "/{bot_id}")
    async def rename(bot_id: int, change: BotName, url: str = Depends(directory.authorize)):
        renamed = await directory.request(
            "PATCH", f"{url}/{bot_id}", json={"name": change.name.strip()}
        )
        return executions.describe([renamed])[0]

    return router
