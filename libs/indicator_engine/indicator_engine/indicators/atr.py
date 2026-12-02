"""Average true range with an arithmetic mean seed and Wilder smoothing."""

import numpy as np

from ..catalog import IndicatorRegistration
from ..core.bars import BarTensor
from ..core.history import InputHistory, seed_decay_bars
from ..core.spec import IndicatorSpec
from ..core.tensor import Tensor
from .base import IndicatorBase


class ATR(IndicatorBase):
    spec = IndicatorSpec(
        id="atr",
        name="Average True Range",
        parameters={"length": {"type": "int", "default": 14, "min": 1}},
        outputs=["atr"],
        required_fields=["high", "low", "close"],
        supports_update=True,
        supports_vectorized=False,
        warmup_fn=lambda params: int(params.get("length", 14)),
        input_history_fn=lambda params: InputHistory(
            predecessor_bars=int(params.get("length", 14))
            + seed_decay_bars(1 / int(params.get("length", 14)))
        ),
    )

    def batch(self, data: BarTensor, params: dict) -> Tensor:
        return self._calculate(data, params, capture_state=False)[0]

    def batch_with_state(self, data: BarTensor, params: dict) -> tuple[Tensor, dict | None]:
        return self._calculate(data, params, capture_state=True)

    def _calculate(
        self, data: BarTensor, params: dict, *, capture_state: bool
    ) -> tuple[Tensor, dict | None]:
        length = params.get("length", 14)
        if type(length) is not int or length < 1:
            raise ValueError("ATR length must be a positive integer")
        indices = [
            int(np.flatnonzero(data.fields == field)[0]) for field in self.spec.required_fields
        ]
        high, low, close = (data.data[:, :, idx] for idx in indices)
        ranges = high - low
        ranges[1:] = np.maximum(high[1:], close[:-1]) - np.minimum(low[1:], close[:-1])
        values = np.empty_like(ranges, dtype=float)
        for asset in range(len(data.assets)):
            average = 0.0
            for i, current in enumerate(ranges[:, asset]):
                divisor = min(i + 1, length)
                average = (average * (divisor - 1) + current) / divisor
                values[i, asset] = average
        state = None
        count = len(values)
        if capture_state and count:
            prior = (
                (close[-2], values[-2].copy())
                if count > 1
                else (np.full(len(data.assets), np.nan), np.zeros(len(data.assets)))
            )
            state = dict(
                indices=indices,
                length=length,
                count=count,
                timestamp=data.timestamp_ms(-1),
                latest=(close[-1], values[-1].copy()),
                prior=prior,
            )
        values[: length - 1] = np.nan
        return (
            Tensor(
                data=values[:, :, None],
                dims=("time", "asset", "output"),
                coords={"time": data.time, "asset": data.assets, "output": np.array(["atr"])},
            ),
            state,
        )

    def init_state(self, data: BarTensor, params: dict) -> dict:
        _, state = self.batch_with_state(data, params)
        if state is None:
            raise ValueError("ATR initialization requires candles")
        return state

    def update(self, state: dict, *, new_row, asset_mask, timestamp_ms):
        revision = timestamp_ms == state["timestamp"]
        previous_close, average = state["prior"] if revision else state["latest"]
        count = state["count"] if revision else state["count"] + 1
        high, low, close = new_row[:, state["indices"]].T
        true_range = high - low
        if count > 1:
            true_range = np.maximum(high, previous_close) - np.minimum(low, previous_close)
        divisor = min(count, state["length"])
        value = (average * (divisor - 1) + true_range) / divisor
        latest = (
            np.where(asset_mask, close, state["latest"][0] if revision else np.nan),
            np.where(asset_mask, value, state["latest"][1] if revision else np.nan),
        )
        state = {
            **state,
            "count": count,
            "timestamp": timestamp_ms,
            "prior": (previous_close, average),
            "latest": latest,
        }
        output = latest[1] if count >= state["length"] else np.full_like(value, np.nan)
        return state, output[:, None]


ATR_REGISTRATION = IndicatorRegistration(
    public_id=9,
    implementation=ATR,
    supports_live=True,
    overlay=False,
    outputs={"atr": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#00897B"}}},
)
