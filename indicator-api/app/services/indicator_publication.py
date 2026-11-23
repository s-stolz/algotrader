"""Latest points and their exact output cursor, scoped to one worker lifetime."""

from __future__ import annotations

import json


class IndicatorPublication:
    def __init__(self):
        self.cursor = "0-0"
        self.points: dict[int, dict] = {}

    async def initialize(self, redis, key):
        rows = await redis.xrevrange(key, count=1)
        self.cursor = rows[0][0] if rows else "0-0"

    def snapshot(self):
        return {"cursor": self.cursor, "points": list(self.points.values())}

    async def publish(self, redis, key, payload, maxlen):
        fields = {**payload, "after": self.cursor}
        self.cursor = await redis.xadd(key, fields, maxlen=maxlen, approximate=True)
        ts = int(payload["t"])
        self.points[ts] = {"timestamp_ms": ts, "values": json.loads(payload["d"])}
        if payload.get("replay") == "1":
            self.points[ts]["replay"] = True
        self.points = {t: self.points[t] for t in sorted(self.points)[-2:]}
