"""Reuse incremental outputs at the same completed candle that produced them."""

from __future__ import annotations

from dataclasses import replace
from typing import Mapping

import numpy as np
import pandas as pd
from domain.types import BarView
from strategies.base import StrategyDefinition

from data.feature_stream import EventDrivenFeatureStream, FeatureSnapshot, _base_feature_values
from data.indicator_inputs import needs_source_inputs
from data.reuse.features import FeatureSeries
from data.reuse.shared import RunCache, active_cache


def feature_stream(
    *,
    strategy: StrategyDefinition,
    symbol: str,
    timeframe: str,
    bars: pd.DataFrame,
    feature_bars: Mapping[str, pd.DataFrame] | None,
):
    uses_source_inputs = needs_source_inputs(strategy)
    cache = active_cache.get()
    if cache is None:
        return EventDrivenFeatureStream(
            strategy=strategy,
            symbol=symbol,
            timeframe=timeframe,
            bars=bars if uses_source_inputs else None,
            feature_bars=feature_bars,
        )
    return CachedFeatureStream(
        cache, strategy, symbol, timeframe, bars, feature_bars, uses_source_inputs
    )


class CachedFeatureStream:
    def __init__(
        self,
        cache: RunCache,
        strategy: StrategyDefinition,
        symbol: str,
        timeframe: str,
        bars: pd.DataFrame,
        feature_bars: Mapping[str, pd.DataFrame] | None,
        uses_source_inputs: bool,
    ) -> None:
        self.cache = cache
        self.uses_source_inputs = uses_source_inputs
        self.timestamps = bars["timestamp_ms"].to_numpy(dtype=np.int64)
        self.position = 0
        self.readers = {}
        self.writers = {}
        missing = []
        series = FeatureSeries(
            cache, "source_update" if uses_source_inputs else "update", bars, feature_bars
        )
        for item in strategy.indicator_requirements:
            identity = series.identity(item)
            entry = cache.find(*identity)
            if entry is not None:
                cache.counts.indicator_hits += 1
                self.readers[item.feature_name] = cache.array(entry)
            else:
                allocation = cache.allocate(*identity, (len(bars),))
                if allocation is not None:
                    self.writers[item.feature_name] = allocation
                missing.append(item)
        # Separate incremental states expose each indicator's own readiness during warmup.
        self.streams = {
            item.feature_name: EventDrivenFeatureStream(
                strategy=replace(strategy, indicator_requirements=(item,)),
                symbol=symbol,
                timeframe=timeframe,
                bars=bars if uses_source_inputs else None,
                feature_bars=feature_bars,
            )
            for item in missing
        }

    def update(self, bar: BarView) -> FeatureSnapshot | None:
        i = self.position
        if bar.timestamp_ms != self.timestamps[i]:
            raise ValueError("Indicator input differs from the planned candle sequence")
        features = _base_feature_values(bar)
        values = {name: column[i] for name, column in self.readers.items()}
        for name, stream in self.streams.items():
            snapshot = stream.update(bar)
            value = snapshot.features[name] if snapshot is not None else np.nan
            values[name] = value
            if name in self.writers:
                self.writers[name][1][i] = value
        self.position += 1
        if self.position == len(self.timestamps):
            self.cache.completed.extend(entry for entry, _ in self.writers.values())
        ready = all(np.isfinite(value) for value in values.values())
        if self.uses_source_inputs:
            features["indicators_available"] = float(ready)
        elif not ready:
            return None
        features.update(values)
        return FeatureSnapshot(bar.timestamp_ms, bar.symbol, features)
