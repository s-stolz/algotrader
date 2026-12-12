"""Strategy contracts and reusable helpers."""

from pkgutil import extend_path

# Source checkouts can contribute strategies.custom alongside installed builders.
__path__ = extend_path(__path__, __name__)

from .base import (
    BarStrategyModel,
    IndicatorFeatureRequirement,
    ProtectiveExitSpec,
    StrategyDefinition,
)
from .conditions import ConditionRule, above, below, crossover, crossunder
from .registry import resolve_strategy

__all__ = [
    "BarStrategyModel",
    "ConditionRule",
    "IndicatorFeatureRequirement",
    "ProtectiveExitSpec",
    "StrategyDefinition",
    "above",
    "below",
    "crossover",
    "crossunder",
    "resolve_strategy",
]
