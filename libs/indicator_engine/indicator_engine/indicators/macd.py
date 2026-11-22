from __future__ import annotations

from functools import lru_cache
from typing import Dict

import numpy as np

from ..catalog import IndicatorRegistration
from ..core import history
from ..core.bars import BarTensor
from ..core.history import InputHistory
from ..core.spec import IndicatorSpec
from ..core.tensor import Tensor
from .base import IndicatorBase
from .utils import ema


def _periods(params: Dict) -> tuple[int, int, int]:
    return int(params.get("fast", 12)), int(params.get("slow", 26)), int(params.get("signal", 9))


@lru_cache(maxsize=256)
def _predecessors(fast: int, slow: int, signal: int, tolerance: float) -> int:
    if min(fast, slow, signal) < 1 or not 0 < tolerance < 1:
        raise ValueError("MACD requires positive periods and a seed tolerance between zero and one")
    fast_r, slow_r, signal_r = (1 - 2 / (n + 1) for n in (fast, slow, signal))
    if max(fast_r, slow_r, signal_r) == 1:
        raise ValueError("MACD period exceeds numerical precision")
    # With unit starting error in each price EMA, their sum bounds the MACD
    # line's error. The signal carries its old error plus the smoothed line error.
    transition = np.array(
        [
            [fast_r, 0, 0],
            [0, slow_r, 0],
            [(1 - signal_r) * fast_r, (1 - signal_r) * slow_r, signal_r],
        ]
    )
    bounds = np.array([1.0, 1.0, 2.0])
    # The sum bounds all three outputs (including line minus signal) and is
    # monotone. Search powers of two to avoid per-bar work for long periods.
    powers = []
    while np.sum(transition @ bounds) > tolerance:
        powers.append(transition)
        transition = transition @ transition
    count = 0
    for i in reversed(range(len(powers))):
        candidate = powers[i] @ bounds
        if candidate.sum() > tolerance:
            bounds = candidate
            count += 1 << i
    return count + 1


class MACD(IndicatorBase):
    """Moving Average Convergence Divergence (MACD)."""

    spec = IndicatorSpec(
        id="macd",
        name="Moving Average Convergence Divergence",
        parameters={
            "fast": {"type": "int", "default": 12, "min": 1},
            "slow": {"type": "int", "default": 26, "min": 1},
            "signal": {"type": "int", "default": 9, "min": 1},
            "source": {
                "type": "string",
                "default": "close",
                "options": ["close", "open", "high", "low"],
            },
        },
        outputs=["macd", "signal", "hist"],
        required_fields=["close"],
        supports_update=True,
        supports_vectorized=False,
        input_history_fn=lambda p: InputHistory(
            predecessor_bars=_predecessors(*_periods(p), history.MAX_SEED_INFLUENCE)
        ),
        warmup_fn=lambda params: int(params.get("slow", 26)) + int(params.get("signal", 9)),
    )

    def batch(self, data: BarTensor, params: Dict) -> Tensor:
        return self._calculate(data, params, with_state=False)[0]

    def batch_with_state(self, data: BarTensor, params: Dict) -> tuple[Tensor, dict | None]:
        return self._calculate(data, params, with_state=True)

    def _calculate(
        self, data: BarTensor, params: Dict, *, with_state: bool
    ) -> tuple[Tensor, dict | None]:
        """Calculate all lines and optionally retain both sides of the last revision."""
        source = params.get("source", "close")
        if source not in data.fields:
            raise KeyError(f"Field not found: {source}")
        source_idx = int(np.where(data.fields == source)[0][0])
        periods = _periods(params)
        fast, slow, signal = self._components(data.data[:, :, source_idx], periods)
        macd = fast - slow
        out = np.stack([macd, signal, macd - signal], axis=2)
        warmup = self.spec.warmup(params)
        out[: warmup - 1] = np.nan
        tensor = Tensor(
            data=out,
            dims=("time", "asset", "output"),
            coords={
                "time": data.time,
                "asset": data.assets,
                "output": np.array(["macd", "signal", "hist"], dtype=object),
            },
        )
        if not with_state or len(data.time) < warmup:
            return tensor, None
        return tensor, {
            "source_idx": source_idx,
            "periods": periods,
            "prior": np.stack([fast[-2], slow[-2], signal[-2]]),
            "latest": np.stack([fast[-1], slow[-1], signal[-1]]),
            "timestamp": data.timestamp_ms(-1),
        }

    @staticmethod
    def _components(series, periods):
        fast = ema(series, periods[0])
        slow = ema(series, periods[1])
        return fast, slow, ema(fast - slow, periods[2])

    def init_state(self, data: BarTensor, params: Dict) -> Dict:
        """Seed through the prior bar; UpdateEngine applies the current row next."""
        source_idx = int(np.where(data.fields == params.get("source", "close"))[0][0])
        periods = _periods(params)
        components = self._components(data.data[:-1, :, source_idx], periods)
        previous = np.stack([values[-1] for values in components])
        return {
            "source_idx": source_idx,
            "periods": periods,
            "latest": previous,
            "prior": previous,
            "timestamp": None,
        }

    def update(self, state: Dict, *, new_row, asset_mask, timestamp_ms):
        """Advance the recurrence, replacing rather than compounding same-bar updates."""
        previous = state["prior"] if state["timestamp"] == timestamp_ms else state["latest"]
        fast, slow, signal = state["periods"]
        source = new_row[:, state["source_idx"]]
        fast_values = ema(np.stack([previous[0], source]), fast)[-1]
        slow_values = ema(np.stack([previous[1], source]), slow)[-1]
        macd_values = fast_values - slow_values
        signal_values = ema(np.stack([previous[2], macd_values]), signal)[-1]
        latest = np.where(
            asset_mask, np.stack([fast_values, slow_values, signal_values]), state["latest"]
        )
        state = {**state, "prior": previous, "latest": latest, "timestamp": timestamp_ms}
        macd_values = latest[0] - latest[1]
        return state, np.stack([macd_values, latest[2], macd_values - latest[2]], axis=1)


MACD_REGISTRATION = IndicatorRegistration(
    public_id=4,
    implementation=MACD,
    supports_live=True,
    overlay=False,
    outputs={
        "hist": {
            "type": "histogram",
            "plotOptions": {
                "color": "#089981",
                "negativeColor": "#f23645",
                "priceFormat": {"minMove": 1e-05},
            },
        },
        "macd": {
            "type": "line",
            "plotOptions": {
                "lineWidth": 2,
                "color": "#2962ff",
                "priceFormat": {"minMove": 1e-05},
            },
        },
        "signal": {
            "type": "line",
            "plotOptions": {
                "lineWidth": 2,
                "color": "#f23645",
                "priceFormat": {"minMove": 1e-05},
            },
        },
    },
)
