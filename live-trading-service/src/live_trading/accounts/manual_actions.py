"""Submit once and reconcile outcomes without replaying broker commands."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from live_trading.accounts.workspace import Supervisor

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

    def validate_size(self):
        size = Decimal(self.remaining)
        if (
            not 0 < size * 100 < 2**63
            or (self.action == "close" and not 0 < Decimal(self.quantity or "0") <= size)
            or (self.action == "cancel" and self.quantity is not None)
        ):
            raise HTTPException(422, "Invalid quantity for this row.")


class ManualActions:
    def __init__(
        self,
        broker_url: str,
        accessor_url: str,
        transport: httpx.AsyncBaseTransport | None,
        supervisor: Supervisor,
    ):
        self.broker = broker_url.rstrip("/") + "/accounts/actions"
        self.store = accessor_url.rstrip("/") + "/manual-actions"
        self.transport = transport
        self.supervisor = supervisor

    async def unresolved(
        self, client: httpx.AsyncClient, environment: str, account_id: str
    ) -> list:
        response = await client.get(
            self.store, params={"environment": environment, "accountId": account_id}
        )
        response.raise_for_status()
        return response.json()

    async def submit(self, intent: Intent) -> dict:
        intent.validate_size()
        body = intent.model_dump(mode="json", by_alias=True)
        async with httpx.AsyncClient(transport=self.transport, timeout=30) as client:
            response = await client.post(self.store, json=body)
            if response.status_code == 409:
                raise HTTPException(409, response.json()["detail"])
            response.raise_for_status()
            record = response.json()
            if response.status_code != 201:
                return record
            try:
                reason = await self.supervisor.admit_action(record)
            except TimeoutError:
                reason = "Account readiness check timed out. Refresh before trading."
            if reason:
                return await self.save(client, record, dict(status="rejected", reason=reason))
            if intent.action == "cancel":
                # Recovery must know the verified target even if the broker reply is lost.
                record = await self.save(
                    client, record, dict(status="pending", orderId=intent.target_id)
                )
                if record["status"] in {"confirmed", "rejected"}:
                    return record
            outcome = await self.dispatch(client, body)
            record = await self.save(client, record, outcome)
            return await self.resolve(client, record)

    async def dispatch(self, client: httpx.AsyncClient, body: dict) -> dict:
        try:
            response = await client.post(
                self.broker, headers={"X-Account-Id": body["accountId"]}, json=body
            )
            if response.status_code in {403, 409, 422} or (
                response.status_code == 503
                and response.headers.get("X-Broker-Dispatch") == "not-sent"
            ):
                detail = response.json()["detail"]
                return dict(
                    status="rejected",
                    reason=detail if isinstance(detail, str) else "Invalid request",
                )
            response.raise_for_status()
            result = response.json()
            if result["status"] in {"pending", "rejected"}:
                return result
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        return dict(status="unknown")

    async def check(self, command_id: UUID, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        async with httpx.AsyncClient(transport=self.transport, timeout=30) as client:
            result = await client.get(f"{self.store}/{command_id}")
            if result.status_code == 404:
                raise HTTPException(404, "Unknown action")
            result.raise_for_status()
            return await self.resolve(client, result.json())

    async def resolve(self, client: httpx.AsyncClient, record: dict) -> dict:
        if record["status"] not in {"pending", "unknown"}:
            return record
        body = {k: v for k, v in record.items() if k not in {"status", "reason"}}
        outcome = dict(status="unknown")
        try:
            result = await client.post(
                self.broker + "/readback", headers={"X-Account-Id": record["accountId"]}, json=body
            )
            result.raise_for_status()
            evidence = result.json()
            if evidence["status"] in {"confirmed", "rejected"}:
                outcome = evidence
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        return await self.save(client, record, outcome)

    async def save(self, client: httpx.AsyncClient, record: dict, outcome: dict) -> dict:
        response = await client.patch(f"{self.store}/{record['commandId']}", json=outcome)
        response.raise_for_status()
        updated = response.json()
        if updated["status"] != record["status"]:
            await self.supervisor.report_action(updated)
        return updated
