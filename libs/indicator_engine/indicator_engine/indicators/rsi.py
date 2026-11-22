from __future__ import annotations

from typing import Dict

import numpy as np

from ..catalog import IndicatorRegistration
from ..core.bars import BarTensor
from ..core.history import InputHistory, seed_decay_bars
from ..core.spec import IndicatorSpec
from ..core.tensor import Tensor
from .base import IndicatorBase


def _input_history(params: Dict) -> InputHistory:
    length = int(params.get("length", 14))
    if length <= 0:
        raise ValueError("length must be > 0")
    return InputHistory(predecessor_bars=length + seed_decay_bars(1.0 / length))


class RSI(IndicatorBase):
    """Relative Strength Index (RSI)."""

    spec = IndicatorSpec(
        id="rsi",
        name="Relative Strength Index",
        parameters={
            "length": {"type": "int", "default": 14, "min": 1},
            "source": {
                "type": "string",
                "default": "close",
                "options": ["close", "open", "high", "low"],
            },
        },
        outputs=["rsi"],
        required_fields=["close"],
        supports_update=True,
        input_history_fn=_input_history,
        supports_vectorized=False,
        warmup_fn=lambda params: int(params.get("length", 14)) + 1,
    )

    def batch(self, data: BarTensor, params: Dict) -> Tensor:
        return self._calculate(data, params, capture_state=False)[0]

    def batch_with_state(self, data: BarTensor, params: Dict) -> tuple[Tensor, dict | None]:
        return self._calculate(data, params, capture_state=True)

    def _calculate(
        self, data: BarTensor, params: Dict, *, capture_state: bool
    ) -> tuple[Tensor, dict | None]:
        length = int(params.get("length", 14))
        if length <= 0:
            raise ValueError("length must be > 0")
        source_idx = _source_index(data, params)
        series = data.data[:, :, source_idx]
        values = np.full(series.shape, np.nan)
        state = None
        if len(series) > length:
            gains, losses = _smoothed_changes(series, length)
            values[length:] = _rsi_values(gains[length:], losses[length:])
            if capture_state:
                timestamp = data.timestamp_ms(-1)
                prior = np.stack((series[-2], gains[-2], losses[-2]))
                latest = np.stack((series[-1], gains[-1], losses[-1]))
                state = {
                    "length": length,
                    "source_idx": source_idx,
                    "timestamp": timestamp,
                    "seed_timestamp": timestamp if len(series) == length + 1 else None,
                    "prior": prior,
                    "latest": latest,
                }
        return (
            Tensor(
                data=values[:, :, np.newaxis],
                dims=("time", "asset", "output"),
                coords={"time": data.time, "asset": data.assets, "output": np.array(["rsi"])},
            ),
            state,
        )

    def init_state(self, data: BarTensor, params: Dict) -> dict:
        # The engine supplies the first ready candle and immediately calls update
        # on that timestamp. Its predecessor must support revision of the seed.
        _, state = self.batch_with_state(data, params)
        if state is None:
            raise ValueError("RSI initialization requires length + 1 candles")
        return state

    def update(self, state: dict, *, new_row, asset_mask, timestamp_ms):
        previous = state["prior"] if timestamp_ms == state["timestamp"] else state["latest"]
        length = state["length"]
        price = new_row[:, state["source_idx"]]
        change = price - previous[0]
        # Match batch semantics: an invalid seed stays unavailable, while
        # an undefined change after seeding contributes zero gain and loss.
        if timestamp_ms == state["seed_timestamp"]:
            gain = (previous[1] + np.maximum(change, 0.0)) / length
            loss = (previous[2] + np.maximum(-change, 0.0)) / length
        else:
            gain = ((length - 1) * previous[1] + np.where(change > 0, change, 0.0)) / length
            loss = ((length - 1) * previous[2] + np.where(change < 0, -change, 0.0)) / length
        latest = np.where(asset_mask, np.stack((price, gain, loss)), state["latest"])
        state = {**state, "prior": previous, "latest": latest, "timestamp": timestamp_ms}
        return state, _rsi_values(latest[1], latest[2])[:, np.newaxis]


def _source_index(data: BarTensor, params: Dict) -> int:
    source = params.get("source", "close")
    if source not in data.fields:
        raise KeyError(f"Field not found: {source}")
    return int(np.flatnonzero(data.fields == source)[0])


def _smoothed_changes(series: np.ndarray, length: int) -> tuple[np.ndarray, np.ndarray]:
    change = np.diff(series, axis=0)
    gains = np.empty_like(series, dtype=np.float64)
    losses = np.empty_like(gains)
    for averages, changes in ((gains, change), (losses, -change)):
        # The row before the first output carries the partial sum for a seed
        # revision. All subsequent rows carry Wilder's smoothed averages.
        averages[length - 1] = np.maximum(changes[: length - 1], 0.0).sum(axis=0)
        averages[length] = (averages[length - 1] + np.maximum(changes[length - 1], 0.0)) / length
        increments = np.where(changes > 0, changes, 0.0)
        for asset in range(series.shape[1]):
            value = averages[length, asset]
            for row in range(length + 1, len(series)):
                value = ((length - 1) * value + increments[row - 1, asset]) / length
                averages[row, asset] = value
    return gains, losses


def _rsi_values(gain: np.ndarray, loss: np.ndarray) -> np.ndarray:
    ratio = np.divide(gain, loss, out=np.full(gain.shape, np.inf), where=loss != 0)
    return 100.0 - 100.0 / (1.0 + ratio)


RSI_REGISTRATION = IndicatorRegistration(
    public_id=2,
    implementation=RSI,
    supports_live=True,
    overlay=False,
    outputs={"rsi": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#7E57C2"}}},
)
