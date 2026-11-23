"""One cursor-driven reader per series and one ordered sender per subscriber."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Protocol

from db_accessor_client.live_candles import ChartPointBatch

log = logging.getLogger(__name__)


class Feed(Protocol):
    async def snapshot(self) -> ChartPointBatch: ...
    def changes(self, *, count: int, block: int) -> AsyncIterator[ChartPointBatch]: ...


class IndicatorFeed:
    def __init__(self, redis, client, meta):
        self.redis, self.client, self.meta = redis, client, meta
        self.cursor = "0-0"

    async def snapshot(self):
        snap = await self.client.snapshot(self.meta["stream_id"])
        self.cursor = snap["cursor"]
        return ChartPointBatch(snap["points"], True, self.cursor)

    async def changes(self, *, count, block):
        while True:
            rows = await self.redis.xread(
                {self.meta["redis_stream_key"]: self.cursor}, count=count, block=block
            )
            for _, entries in rows:
                for cursor, fields in entries:
                    if fields.get("after") != self.cursor:
                        yield await self.snapshot()
                        break
                    self.cursor = cursor
                    point = dict(timestamp_ms=int(fields["t"]), values=json.loads(fields["d"]))
                    if fields.get("replay") == "1":
                        point["replay"] = True
                    yield ChartPointBatch([point], False, cursor)


class ChartFanout:
    def __init__(self, feed: Feed, kind: str, identity: dict):
        self.feed, self.kind, self.identity = feed, kind, identity
        self.tail: dict[int, dict] = {}
        self.cursor: str | None = None
        self.subscribers: dict[tuple[int, str | None], tuple[asyncio.Queue, asyncio.Task]] = {}
        self.task = asyncio.create_task(self.run())

    def snapshot_message(self):
        return {
            "type": self.kind + "Snapshot",
            "points": list(self.tail.values()),
            "cursor": self.cursor,
        }

    def join(self, client_id: int, ws, identity):
        key = (client_id, identity.get("clientIndicatorId"))
        self._remove(key)
        queue = asyncio.Queue(maxsize=512)

        async def send():
            try:
                while True:
                    message = await queue.get()
                    await ws.send(json.dumps({**self.identity, **identity, **message}))
            except Exception:
                log.exception("Chart delivery interrupted")
                await ws.close()

        self.subscribers[key] = (queue, asyncio.create_task(send()))
        if self.cursor is not None:
            queue.put_nowait(self.snapshot_message())

    def has_client(self, client_id):
        return any(key[0] == client_id for key in self.subscribers)

    def _remove(self, key):
        subscriber = self.subscribers.pop(key, None)
        if subscriber:
            subscriber[1].cancel()

    def leave(self, client_id, local_id=None):
        for key in list(self.subscribers):
            if key[0] == client_id and (local_id is None or local_id == key[1]):
                self._remove(key)

    def close(self):
        self.task.cancel()
        for key in list(self.subscribers):
            self._remove(key)

    def _replace_backlog(self, queue, remaining):
        snapshot = self.snapshot_message()
        dropped = [queue.get_nowait() for _ in range(queue.qsize())]
        if self.kind == "indicator":
            times = []
            for frame in [*dropped, *remaining]:
                if "replayRange" in frame:
                    times.extend(frame["replayRange"])
                for point in frame.get("points", [frame]):
                    if point.get("replay"):
                        times.append(point["timestamp_ms"])
            if times:
                snapshot["replayRange"] = [min(times), max(times)]
        queue.put_nowait(snapshot)

    def publish(self, batch: ChartPointBatch):
        self.cursor = batch.cursor
        if batch.snapshot:
            self.tail.clear()
        for point in batch.points:
            self.tail[point["timestamp_ms"]] = point
        self.tail = {t: self.tail[t] for t in sorted(self.tail)[-2:]}
        messages = (
            [self.snapshot_message()]
            if batch.snapshot
            else [{**point, "type": self.kind + "Update"} for point in batch.points]
        )
        for queue, _ in self.subscribers.values():
            for index, message in enumerate(messages):
                if queue.full():
                    self._replace_backlog(queue, messages[index:])
                    break
                queue.put_nowait(message)

    async def run(self):
        delay = 1
        while True:
            try:
                self.publish(await self.feed.snapshot())
                async for batch in self.feed.changes(count=100, block=1000):
                    self.publish(batch)
                    delay = 1
            except Exception:
                self.cursor = None
                log.exception("Refreshing chart stream after interrupted delivery")
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)
