"""History policies for rolling and unbounded buffers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from .session import SessionWindow

# Maximum fraction of an initial-state discrepancy remaining at the first output.
MAX_SEED_INFLUENCE = 1e-6

UTC_DAY_MS = 86_400_000


def validate_daily_interval(interval_ms: int) -> None:
    if interval_ms <= 0 or UTC_DAY_MS % interval_ms:
        raise ValueError("Daily anchored indicators require a timeframe dividing a UTC day")


def seed_decay_bars(alpha: float) -> int:
    """Preceding updates needed to reduce initial seed influence to the shared tolerance."""
    if not 0 < MAX_SEED_INFLUENCE < 1:
        raise ValueError("MAX_SEED_INFLUENCE must be strictly between zero and one")
    if not 0 < alpha <= 1:
        raise ValueError("alpha must be in (0, 1]")
    if alpha == 1:
        return 0
    return math.ceil(math.log(MAX_SEED_INFLUENCE) / math.log1p(-alpha))


@dataclass(frozen=True)
class InputHistoryPlan:
    """Fetch calculation rows from start_ms and predecessors strictly before it.

    Predecessors are available candles, not synthetic timeframe slots. Callers
    retain their original output bounds and trim only after calculation.
    """

    start_ms: int
    predecessor_bars: int = 0


@dataclass(frozen=True)
class InputHistory:
    """Calculation history, independent of output warmup and buffer retention."""

    anchor: Literal["rolling", "utc_day", "daily"] = "rolling"
    predecessor_bars: int = 0
    session: SessionWindow = field(default_factory=SessionWindow)

    def __post_init__(self) -> None:
        if self.anchor not in ("rolling", "utc_day", "daily"):
            raise ValueError(f"Invalid history anchor: {self.anchor}")
        if self.predecessor_bars < 0:
            raise ValueError("predecessor_bars must be nonnegative")
        if self.anchor == "utc_day" and self.session != SessionWindow():
            raise ValueError(
                "utc_day history requires the full UTC day; use daily for custom sessions"
            )

    def plan(self, *, start_ms: int, warmup_bars: int) -> InputHistoryPlan:
        """Resolve a fetch anchor without guessing across market closures."""
        if warmup_bars < 1:
            raise ValueError("warmup_bars must be positive")
        if self.anchor == "utc_day":
            return InputHistoryPlan(
                start_ms=(start_ms // UTC_DAY_MS) * UTC_DAY_MS,
                predecessor_bars=self.predecessor_bars,
            )
        if self.anchor == "daily":
            return InputHistoryPlan(
                start_ms=self.session.bounds(start_ms).day_start_ms,
                predecessor_bars=self.predecessor_bars,
            )
        return InputHistoryPlan(
            start_ms=start_ms,
            predecessor_bars=max(warmup_bars - 1, self.predecessor_bars),
        )


@dataclass(frozen=True)
class HistoryPolicy:
    """Controls how many rows a buffer retains.

    mode:
        - "rolling": keep only the last max_rows entries.
        - "unbounded": grow as needed (optionally with initial max_rows capacity).
    """

    mode: Literal["unbounded", "rolling"] = "rolling"
    max_rows: int | None = None

    def __post_init__(self) -> None:
        if self.mode not in ("unbounded", "rolling"):
            raise ValueError(f"Invalid mode: {self.mode}")
        if self.mode == "rolling":
            if self.max_rows is None or self.max_rows <= 0:
                raise ValueError("rolling mode requires max_rows > 0")
        if self.max_rows is not None and self.max_rows <= 0:
            raise ValueError("max_rows must be > 0 when provided")
