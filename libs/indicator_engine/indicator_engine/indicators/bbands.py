from __future__ import annotations

from typing import Dict

import numpy as np

from ..catalog import IndicatorRegistration
from ..core.bars import BarTensor
from ..core.history import InputHistory, seed_decay_bars
from ..core.spec import IndicatorSpec
from ..core.tensor import Tensor
from .base import IndicatorBase
from .utils import ema, rolling_mean, rolling_std


def _input_history(params: Dict) -> InputHistory:
    if params.get("ma_mode", "SMA") == "EMA":
        length = int(params.get("length", 20))
        return InputHistory(predecessor_bars=max(length - 1, seed_decay_bars(2.0 / (length + 1))))
    return InputHistory()


def _rolling_center_and_spread(series, length, exponential):
    if length < 1:
        raise ValueError("length must be positive")
    if not exponential:
        return rolling_mean(series, length), rolling_std(series, length)
    center = ema(series, length)
    spread = np.full_like(series, np.nan, dtype=np.float64)
    if len(series) >= length:
        windows = np.lib.stride_tricks.sliding_window_view(series, length, axis=0)
        # NumPy's centered variance is stable on nearly flat high-priced markets.
        # Chunk the reduction so its working memory stays bounded on long backtests.
        block_rows = max(1, 131072 // (length * max(1, series.shape[1])))
        for start in range(0, len(windows), block_rows):
            block = windows[start : start + block_rows]
            rows = slice(start + length - 1, start + length - 1 + len(block))
            spread[rows] = np.std(block, axis=-1)
    return center, spread


class BBANDS(IndicatorBase):
    """Bollinger Bands."""

    spec = IndicatorSpec(
        id="bbands",
        name="Bollinger Bands",
        parameters={
            "length": {"type": "int", "default": 20, "min": 1},
            "lower_std": {"type": "float", "default": 2.0, "min": 0.0},
            "upper_std": {"type": "float", "default": 2.0, "min": 0.0},
            "ma_mode": {
                "type": "string",
                "default": "SMA",
                "options": ["SMA", "EMA"],
            },
            "source": {
                "type": "string",
                "default": "close",
                "options": ["close", "open", "high", "low"],
            },
        },
        outputs=["lower", "mid", "upper"],
        required_fields=["close"],
        input_history_fn=_input_history,
        supports_update=True,
        supports_vectorized=False,
        warmup_fn=lambda params: int(params.get("length", 20)),
    )

    def batch(self, data: BarTensor, params: Dict) -> Tensor:
        return self._calculate(data, params, capture_state=False)[0]

    def batch_with_state(self, data: BarTensor, params: Dict) -> tuple[Tensor, dict | None]:
        return self._calculate(data, params, capture_state=True)

    def _calculate(self, data: BarTensor, params: Dict, *, capture_state: bool):
        length = int(params.get("length", 20))
        exponential = params.get("ma_mode", "SMA") == "EMA"
        source_idx = self._source_index(data, params)
        series = data.data[:, :, source_idx]
        center, spread = _rolling_center_and_spread(series, length, exponential)
        state = None
        if capture_state and exponential and len(series) >= length:
            previous = center[-2] if len(series) > 1 else np.full(len(data.assets), np.nan)
            state = self._state(
                params, source_idx, series[-length:], previous, center[-1], data.timestamp_ms(-1)
            )
        center[: length - 1] = np.nan
        values = self._bands(center, spread, params)
        tensor = Tensor(
            data=values,
            dims=("time", "asset", "output"),
            coords={
                "time": data.time,
                "asset": data.assets,
                "output": np.array(["lower", "mid", "upper"], dtype=object),
            },
        )
        return tensor, state

    @staticmethod
    def _bands(center, spread, params):
        lower = center - float(params.get("lower_std", 2.0)) * spread
        upper = center + float(params.get("upper_std", 2.0)) * spread
        return np.stack([lower, center, upper], axis=-1)

    @staticmethod
    def _source_index(data, params):
        source = params.get("source", "close")
        if source not in data.fields:
            raise KeyError(f"Field not found: {source}")
        return int(np.flatnonzero(data.fields == source)[0])

    @staticmethod
    def _state(params, source_idx, window, prior, latest, timestamp):
        return {
            "params": params,
            "source_idx": source_idx,
            "window": window.copy(),
            "prior": prior.copy(),
            "latest": latest.copy(),
            "timestamp": timestamp,
        }

    def init_state(self, data: BarTensor, params: Dict) -> Dict:
        length = int(params.get("length", 20))
        source_idx = self._source_index(data, params)
        prices = data.data[:-1, :, source_idx]
        previous = np.full(len(data.assets), np.nan)
        if params.get("ma_mode", "SMA") == "EMA" and len(prices):
            previous = ema(prices, length)[-1]
        return self._state(params, source_idx, prices[-length:], previous, previous, None)

    def update(self, state: Dict, *, new_row, asset_mask, timestamp_ms):
        params = state["params"]
        length = int(params.get("length", 20))
        window = state["window"]
        source = new_row[:, state["source_idx"]]
        if timestamp_ms == state["timestamp"]:
            price = np.where(asset_mask, source, window[-1])
            previous = state["prior"]
            history = window[:-1]
        else:
            price = np.where(asset_mask, source, np.nan)
            previous = state["latest"]
            history = window[max(0, len(window) + 1 - length) :]
        window = np.vstack([history, price])
        if params.get("ma_mode", "SMA") == "EMA":
            alpha = 2.0 / (length + 1)
            center = np.where(np.isnan(previous), price, alpha * price + (1 - alpha) * previous)
            spread = np.std(window, axis=0)
        else:
            center = rolling_mean(window, length)[-1]
            spread = rolling_std(window, length)[-1]
        state = {
            **state,
            "window": window,
            "prior": previous,
            "latest": center,
            "timestamp": timestamp_ms,
        }
        return state, self._bands(center, spread, params)


BBANDS_REGISTRATION = IndicatorRegistration(
    public_id=3,
    implementation=BBANDS,
    supports_live=True,
    overlay=True,
    outputs={
        "lower": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#089981"}},
        "mid": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#2962ff"}},
        "upper": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#f23645"}},
    },
)
