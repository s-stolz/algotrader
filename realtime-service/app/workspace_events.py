"""Replay workspace changes from a browser's snapshot cursor on the shared socket."""

import asyncio
import json
import re
from typing import cast

from redis.asyncio import Redis

Batch = list[tuple[str, dict[str, str]]]


class WorkspaceBridge:
    def __init__(self, redis: Redis, environment: str, account_id: str):
        self.redis = redis
        self.environment = environment.lower()
        self.account_id = account_id
        self.key = f"workspace:v1:{self.environment}:{account_id}"
        self.tasks: dict[object, asyncio.Task] = {}

    def subscribe(self, socket, message: dict):
        cursor = message.get("cursor")
        subscription = message.get("subscription")
        if (
            message.get("environment") != self.environment
            or message.get("accountId") != self.account_id
            or not isinstance(cursor, str)
            or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,20}", cursor)
            or not isinstance(subscription, str)
            or not 1 <= len(subscription) <= 64
        ):
            raise ValueError("Invalid account subscription")
        self.unsubscribe(socket)
        self.tasks[socket] = asyncio.create_task(self.follow(socket, cursor, subscription))

    def unsubscribe(self, socket):
        if task := self.tasks.pop(socket, None):
            task.cancel()

    async def follow(self, socket, cursor: str, subscription: str):
        async def send(fields):
            payload = json.dumps({**fields, "type": "workspace", "subscription": subscription})
            async with asyncio.timeout(4):
                await socket.send(payload)

        try:
            while True:
                result = cast(
                    list[tuple[str, Batch]],
                    await self.redis.xread({self.key: cursor}, block=1500, count=129),
                )
                batch = result[0][1] if result else []
                if len(batch) > 128 or not await self.redis.xrange(
                    self.key, min=cursor, max=cursor
                ):
                    break
                if not await self.redis.get(self.key + ":ready"):
                    break
                for next_cursor, fields in batch:
                    if fields["kind"] == "reset":
                        await send({"kind": "reset"})
                        return
                    await send({**fields, "cursor": next_cursor, "previous": cursor})
                    cursor = next_cursor
                await send({"kind": "ready", "cursor": cursor})
        except Exception:
            pass
        try:
            await send({"kind": "gap"})
        except Exception:
            await socket.close()

    async def close(self):
        tasks = list(self.tasks.values())
        for socket in list(self.tasks):
            self.unsubscribe(socket)
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.redis.aclose()
