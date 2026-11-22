from __future__ import annotations

from typing import Dict

import numpy as np

from ..catalog import IndicatorRegistration
from ..core.bars import BarTensor
from ..core.history import InputHistory, seed_decay_bars
from ..core.spec import IndicatorSpec
from ..core.tensor import Tensor
from .base import IndicatorBase
from .utils import ema


def _input_history(params: Dict) -> InputHistory:
    window = int(params.get("window", 20))
    if window <= 0:
        raise ValueError("window must be > 0")
    return InputHistory(predecessor_bars=seed_decay_bars(2.0 / (window + 1)))


class EMA(IndicatorBase):
    """Exponential Moving Average (EMA)."""

    spec = IndicatorSpec(
        id="ema",
        name="Exponential Moving Average",
        parameters={
            "window": {"type": "int", "default": 20, "min": 1},
            "source": {
                "type": "string",
                "default": "close",
                "options": ["close", "open", "high", "low"],
            },
        },
        input_history_fn=_input_history,
        outputs=["ema"],
        required_fields=["close"],
        supports_update=True,
        supports_vectorized=False,
        warmup_fn=lambda params: int(params.get("window", 20)),
    )

    def batch(self, data: BarTensor, params: Dict) -> Tensor:
        tensor, _ = self._calculate(data, params, capture_state=False)
        return tensor

    def batch_with_state(self, data: BarTensor, params: Dict) -> tuple[Tensor, Dict | None]:
        return self._calculate(data, params, capture_state=True)

    def _calculate(
        self, data: BarTensor, params: Dict, *, capture_state: bool
    ) -> tuple[Tensor, Dict | None]:
        window = int(params.get("window", 20))
        source = params.get("source", "close")
        if source not in data.fields:
            raise KeyError(f"Field not found: {source}")
        field_idx = int(np.where(data.fields == source)[0][0])
        series = data.data[:, :, field_idx]
        values = ema(series, window)
        state = None
        if capture_state and len(values) >= window:
            prior = values[-2].copy() if len(values) > 1 else np.full(len(data.assets), np.nan)
            state = self.resume_state(
                field_idx, window, prior, values[-1].copy(), data.timestamp_ms(-1)
            )
        values[: window - 1] = np.nan
        out = values[:, :, np.newaxis]
        tensor = Tensor(
            data=out,
            dims=("time", "asset", "output"),
            coords={
                "time": data.time,
                "asset": data.assets,
                "output": np.array(["ema"], dtype=object),
            },
        )

        return tensor, state

    def init_state(self, data: BarTensor, params: Dict) -> Dict:
        """Seed through the prior bar; UpdateEngine applies the current row next."""
        source_idx = int(np.where(data.fields == params.get("source", "close"))[0][0])
        window = int(params.get("window", 20))
        history = ema(data.data[:-1, :, source_idx], window)
        previous = history[-1] if len(history) else np.full(len(data.assets), np.nan)
        return self.resume_state(source_idx, window, previous, previous, None)

    @staticmethod
    def resume_state(
        source_idx: int,
        window: int,
        prior: np.ndarray,
        latest: np.ndarray,
        timestamp_ms: int | None,
    ) -> Dict:
        """Restore both values so a revision to the last candle uses its predecessor."""
        return {
            "source_idx": source_idx,
            "window": window,
            "latest": latest,
            "prior": prior,
            "timestamp": timestamp_ms,
        }

    def update(self, state: Dict, *, new_row, asset_mask, timestamp_ms):
        """Advance the recurrence, replacing rather than compounding same-bar updates."""
        previous = state["prior"] if state["timestamp"] == timestamp_ms else state["latest"]
        values = ema(np.stack([previous, new_row[:, state["source_idx"]]]), state["window"])[-1]
        latest = np.where(asset_mask, values, state["latest"])
        state = {**state, "prior": previous, "latest": latest, "timestamp": timestamp_ms}
        return state, latest[:, np.newaxis]


EMA_REGISTRATION = IndicatorRegistration(
    public_id=6,
    implementation=EMA,
    supports_live=True,
    overlay=True,
    outputs={"ema": {"type": "line", "plotOptions": {"lineWidth": 2, "color": "#2962ff"}}},
)
