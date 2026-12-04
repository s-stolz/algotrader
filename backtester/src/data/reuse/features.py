"""Identify a calculated indicator series by its actual ordered inputs."""

from __future__ import annotations

from hashlib import sha256
from typing import Callable, Mapping

import numpy as np
import pandas as pd
from indicator_engine import get_registry
from strategies.base import IndicatorFeatureRequirement

from data.reuse.planning import indicator_group
from data.reuse.shared import RunCache, active_cache


class FeatureSeries:
    def __init__(
        self,
        cache: RunCache,
        mode: str,
        bars: pd.DataFrame,
        feature_bars: Mapping[str, pd.DataFrame] | None,
    ) -> None:
        self.cache = cache
        self.mode = mode
        self.symbol = cache.request.symbols[0]
        self.frames = {**(feature_bars or {}), self.symbol: bars}
        self.digests: dict[str, bytes] = {}

    def identity(self, item: IndicatorFeatureRequirement):
        group = indicator_group(self.cache.request, item)
        if group not in self.cache.lease.future and not any(
            e.group == group for e in self.cache.lease.entries
        ):
            return group, ()
        assets = get_registry().get(item.indicator_id).spec.required_assets or []
        sources = tuple(dict.fromkeys([self.symbol, *assets]))
        for source in sources:
            if source not in self.digests:
                digest = sha256()
                frame = self.frames[source]
                for field in ("timestamp_ms", "open", "high", "low", "close", "volume"):
                    if len(frame):
                        dtype = np.int64 if field == "timestamp_ms" else np.float64
                        values = np.asarray(
                            pd.to_numeric(frame[field], errors="coerce"), dtype=dtype
                        )
                        digest.update(np.ascontiguousarray(values))
                self.digests[source] = digest.digest()
        return group, (self.mode, tuple((s, self.digests[s]) for s in sources))


def batch_columns(
    mode: str,
    bars: pd.DataFrame,
    sources: Mapping[str, pd.DataFrame] | None,
    requirements: tuple[IndicatorFeatureRequirement, ...],
    calculate: Callable[[IndicatorFeatureRequirement], np.ndarray],
):
    cache = active_cache.get()
    series = FeatureSeries(cache, mode, bars, sources) if cache else None
    for item in requirements:
        if cache is None or series is None:
            yield item.feature_name, calculate(item)
            continue
        identity = series.identity(item)
        entry = cache.find(*identity)
        if entry is not None:
            cache.counts.indicator_hits += 1
            yield item.feature_name, cache.array(entry)
            continue
        column = calculate(item)
        allocation = cache.allocate(*identity, column.shape)
        if allocation is not None:
            entry, array = allocation
            array[:] = column
            cache.completed.append(entry)
        yield item.feature_name, column
