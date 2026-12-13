"""Replay workspace changes from a browser's snapshot cursor on the shared socket."""

import asyncio
import json
import os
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
        self.routes = json.loads(os.getenv("BROKER_ADDITIONAL_ROUTES", "{}"))
        self.routes[account_id] = self.environment
        self.tasks: dict[object, asyncio.Task] = {}

    def subscribe(self, socket, message: dict):
        cursor = message.get("cursor")
        subscription = message.get("subscription")
        account = message.get("accountId")
        environment = message.get("environment")
        if (
            not isinstance(account, str)
            or environment not in ("demo", "live")
            or self.routes.get(account) != environment
            or not isinstance(cursor, str)
            or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,20}", cursor)
            or not isinstance(subscription, str)
            or not 1 <= len(subscription) <= 64
        ):
            raise ValueError("Invalid account subscription")
        self.unsubscribe(socket)
        self.tasks[socket] = asyncio.create_task(
            self.follow(socket, cursor, subscription, f"workspace:v1:{environment}:{account}")
        )

    def unsubscribe(self, socket):
        if task := self.tasks.pop(socket, None):
            task.cancel()

    async def follow(self, socket, cursor: str, subscription: str, key: str):
        async def send(fields):
            payload = json.dumps({**fields, "type": "workspace", "subscription": subscription})
            async with asyncio.timeout(4):
                await socket.send(payload)

        try:
            renew_at = 0.0
            loop = asyncio.get_running_loop()
            while True:
                if loop.time() >= renew_at:
                    await self.redis.set(key + ":viewed", "1", ex=15)
                    renew_at = loop.time() + 4
                result = cast(
                    list[tuple[str, Batch]],
                    await self.redis.xread({key: cursor}, block=1500, count=129),
                )
                batch = result[0][1] if result else []
                if len(batch) > 128 or not await self.redis.xrange(key, min=cursor, max=cursor):
                    break
                if not await self.redis.get(key + ":ready"):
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
