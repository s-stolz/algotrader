"""Read-only account workspace served independently of backtests and charts."""

import os
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel


class Activity(BaseModel):
    model_config = ConfigDict(strict=True, alias_generator=to_camel)
    id: str
    instrument_id: str
    symbol: str
    side: str
    quantity: str
    price: str | None
    time: int | None


class Snapshot(BaseModel):
    model_config = ConfigDict(strict=True, alias_generator=to_camel)
    account_id: str
    broker: str
    permission: Literal["Trading", "Monitoring only"]
    environment: Literal["demo", "live"]
    mode: str
    currency: str | None
    time: int
    balance: str
    equity: str
    unrealized: str
    used_margin: str | None
    free_margin: str | None
    positions: list[Activity]
    orders: list[Activity]
    deals: list[Activity]
    more_deals: bool


def create_app(broker_url: str, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    app = FastAPI(title="Live Trading Service")

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/account")
    async def account(response: Response) -> Snapshot:
        response.headers["Cache-Control"] = "no-store"
        try:
            async with httpx.AsyncClient(
                base_url=broker_url, transport=transport, timeout=45
            ) as client:
                result = await client.get("/accounts/configured")
                if result.status_code in (401, 403):
                    raise HTTPException(403, "Unauthorized")
                result.raise_for_status()
                return Snapshot.model_validate_json(result.content)
        except (httpx.HTTPError, ValidationError) as exc:
            raise HTTPException(503, "Broker disconnected") from exc

    return app


def configured_app() -> FastAPI:
    return create_app(os.environ["BROKER_SERVICE_BASE_URL"])
