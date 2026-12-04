"""Read stored candle ranges and fetch uncovered intervals from their owner."""

from __future__ import annotations

from typing import NamedTuple, cast

import numpy as np
import pandas as pd
from adapters.db_accessor import HistoricalBarDataAdapter
from db_accessor_client.timeframes import timeframe_to_minutes

from data.reuse.planning import candle_group
from data.reuse.shared import Entry, RunCache

_FIELDS = ("open", "high", "low", "close", "volume")


class CandleQuery(NamedTuple):
    kind: str
    start: int | None
    end: int | None
    limit: int | None


def _query(entry: Entry) -> CandleQuery:
    return cast(CandleQuery, entry.key)


class CachedCandles:
    def __init__(self, source: HistoricalBarDataAdapter, cache: RunCache) -> None:
        self.source = source
        self.cache = cache

    def fetch_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        start_ms: int | None,
        end_ms: int | None,
        exchange: str | None = None,
        limit: int | None = None,
    ) -> pd.DataFrame:
        group = candle_group(self.cache.request, symbol, timeframe)
        kind = "range" if start_ms is not None and end_ms is not None and limit is None else "exact"

        def fetch(start: int | None, end: int | None, count: int | None = limit) -> pd.DataFrame:
            key = CandleQuery(kind, start, end, count)
            existing = self.cache.find(group, key)
            if existing is not None:
                return self._frame(existing, symbol)
            self.cache.counts.candle_requests += 1
            frame = self.source.fetch_bars(
                symbol=symbol,
                timeframe=timeframe,
                exchange=exchange,
                start_ms=start,
                end_ms=end,
                limit=count,
            )
            self._store(group, key, frame)
            return frame

        if start_ms is None and end_ms is not None and limit is not None:
            return self._predecessors(group, symbol, timeframe, end_ms, limit, fetch)
        if kind == "exact" or start_ms is None or end_ms is None:
            return fetch(start_ms, end_ms)
        return self._range(group, symbol, timeframe, start_ms, end_ms, fetch)

    def _range(self, group, symbol, timeframe, start_ms, end_ms, fetch):
        exact = self.cache.find(group, CandleQuery("range", start_ms, end_ms, None))
        if exact is not None:
            return self._frame(exact, symbol)
        ranges = []
        for entry in self.cache.lease.entries:
            if entry.group == group and _query(entry).kind == "range":
                if timeframe != "M1" and entry.materialized is None and entry.shape[1]:
                    # Older accessors do not identify their chosen aggregate source.
                    continue
                left, right = _covered_range(entry, start_ms, end_ms, timeframe)
                if left < right:
                    ranges.append((left, right, entry))
        cursor = start_ms
        parts = []
        for left, right, entry in sorted(ranges, key=lambda span: span[0]):
            left = max(cursor, left)
            if right <= left:
                continue
            if left > cursor:
                parts.append((cursor, left, fetch(cursor, left)))
            parts.append((left, right, self._frame(entry, symbol, left, right)))
            cursor = right
        if cursor < end_ms:
            parts.append((cursor, end_ms, fetch(cursor, end_ms)))
        return _join_ranges(parts, fetch)

    def _predecessors(self, group, symbol, timeframe, end, count, fetch):
        entries = [e for e in self.cache.lease.entries if e.group == group]

        def cached_tail(before, limit):
            for entry in entries:
                query = _query(entry)
                if (
                    query.kind == "exact"
                    and query.start is None
                    and query.end == before
                    and query.limit is not None
                    and (query.limit >= limit or entry.shape[1] < query.limit)
                ):
                    return self._frame(entry, symbol).tail(limit)
            return None

        tail = cached_tail(end, count)
        if tail is not None:
            return tail
        # A count-based aggregate lookup can select a view row before the bounded history.
        if timeframe != "M1":
            return fetch(None, end, count)
        parts = []
        cursor = end
        remaining = count
        spans = sorted(
            (e for e in entries if _query(e).kind == "range"),
            key=lambda e: -int(_query(e).start or 0),
        )
        for entry in spans:
            left, right = _covered_range(entry, 0, cursor, timeframe)
            if right != cursor or left >= right:
                continue
            piece = self._frame(entry, symbol, left, right).tail(remaining)
            parts.append(piece)
            remaining -= len(piece)
            cursor = left
            if not remaining:
                break
        if remaining:
            tail = cached_tail(cursor, remaining)
            parts.append(tail if tail is not None else fetch(None, cursor, remaining))
        return parts[0] if len(parts) == 1 else pd.concat(reversed(parts), ignore_index=True)

    def _store(self, group: str, key: tuple, frame: pd.DataFrame) -> None:
        allocation = self.cache.allocate(
            group, key, (6, len(frame)), materialized=frame.attrs.get("materialized")
        )
        if allocation is None:
            return
        entry, values = allocation
        if len(frame):
            values[0].view(np.int64)[:] = frame["timestamp_ms"].to_numpy(dtype=np.int64)
            for i, field in enumerate(_FIELDS, 1):
                values[i] = np.asarray(
                    pd.to_numeric(frame[field], errors="coerce"), dtype=np.float64
                )
        self.cache.completed.append(entry)

    def _frame(
        self, entry: Entry, symbol: str, left: int | None = None, right: int | None = None
    ) -> pd.DataFrame:
        self.cache.counts.candle_hits += 1
        values = self.cache.array(entry)
        timestamps = values[0].view(np.int64)
        # Raw aggregation can return the leading partial bucket before its requested start.
        start = 0 if left is None or left == _query(entry).start else timestamps.searchsorted(left)
        stop = (
            len(timestamps)
            if right is None or right == _query(entry).end
            else timestamps.searchsorted(right)
        )
        values = values[:, start:stop]
        columns = {"timestamp_ms": values[0].view(np.int64)}
        columns.update(dict(zip(_FIELDS, values[1:], strict=True)))
        frame = pd.DataFrame(columns, copy=False)
        frame.attrs["materialized"] = entry.materialized
        frame.insert(1, "symbol", symbol)
        return frame


def _join_ranges(parts, fetch) -> pd.DataFrame:
    # The accessor returns only view rows if any exist across the whole requested
    # range. An empty slice of a view-backed hit may still have raw history.
    materialized = [
        frame for _, _, frame in parts if frame.attrs.get("materialized") and len(frame)
    ]
    frames = materialized or [
        fetch(left, right) if frame.attrs.get("materialized") and frame.empty else frame
        for left, right, frame in parts
    ]
    return frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)


def _covered_range(entry: Entry, start: int, end: int, timeframe: str) -> tuple[int, int]:
    stored_start, stored_end = _query(entry).start, _query(entry).end
    assert stored_start is not None and stored_end is not None
    left, right = max(stored_start, start), min(stored_end, end)
    if timeframe == "M1":
        return left, right
    # The accessor buckets fixed minute intervals relative to Timescale's Monday origin.
    # An interior cut must be on a bucket boundary; identical outer boundaries can be partial.
    origin = 946_857_600_000  # 2000-01-03 UTC
    interval = timeframe_to_minutes(timeframe) * 60_000
    if stored_start != start:
        left += (origin - left) % interval
    if stored_end != end:
        right -= (right - origin) % interval
    return left, right
