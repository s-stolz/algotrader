"""Resolve a draft against the installed strategy before review and again on save."""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from domain.risk import ProtectionMode, ProtectionSetting, SizingMode, SizingPolicy, positive
from domain.schedule import DailyTradingSchedule
from domain.types import StrategyConfig
from indicator_engine import get_registry
from pydantic import BaseModel, ConfigDict, Field
from strategies.registry import build_strategy
from strategy_engine.indicator_inputs import validate_session_timeframes

from live_trading.bots.strategy_catalog import current_strategy, parameter_labels

DecimalText = Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$", max_length=64)]


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Sizing(Input):
    mode: SizingMode
    value: DecimalText | None = None
    leverage: DecimalText


class Protection(Input):
    mode: ProtectionMode
    value: DecimalText | None = None


class Execution(Input):
    sizing: Sizing
    stop_loss: Protection
    take_profit: Protection
    allowed_directions: Literal["long_and_short", "long_only", "short_only"]
    max_entries_per_day: int | None = Field(default=None, gt=0)
    max_position_quantity: DecimalText | None = None
    daily_schedule: dict[str, int] | None = None

    def validate_sources(self, provides: tuple[str, ...]) -> None:
        if self.max_position_quantity is not None:
            positive("Maximum position quantity", float(self.max_position_quantity))
        DailyTradingSchedule.from_payload(self.daily_schedule)
        for key in ("sizing", "stop_loss", "take_profit"):
            if getattr(self, key).mode == "strategy" and key not in provides:
                raise ValueError(f"The strategy does not provide {key.replace('_', ' ')}.")
        size = self.sizing
        try:
            leverage = Decimal(size.leverage)
        except InvalidOperation as exc:
            raise ValueError("Invalid leverage") from exc
        if leverage < 1:
            raise ValueError("leverage must be at least 1")
        SizingPolicy(size.mode, float(size.value) if size.value else None, float(leverage))
        for exit_setting in (self.stop_loss, self.take_profit):
            value = exit_setting.value
            ProtectionSetting(exit_setting.mode, float(value) if value else None)
        if size.mode in ("risk", "equity_risk") and self.stop_loss.mode == "none":
            raise ValueError("Risk sizing requires an initial stop.")


class BotName(Input):
    name: str = Field(min_length=1, max_length=128, pattern=r"\S")


class MarketInput(Input):
    market_id: int = Field(gt=0)
    instrument_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    timeframe: Literal["M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "H1", "H4", "H12", "D1"]


def required_inputs(strategy, symbol):
    return sorted(
        {
            asset
            for item in strategy.indicator_requirements
            for asset in get_registry().get(item.indicator_id).spec.required_assets or ()
            if asset != symbol
        }
    )


class Draft(BotName):
    inputs: dict[str, MarketInput] = Field(default_factory=dict)
    instrument_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    timeframe: Literal[
        "M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "H1", "H4", "H12", "D1", "W1", "MN1"
    ]
    strategy_id: str
    strategy_version: int = Field(gt=0)
    parameters: dict
    execution: Execution

    def resolve(self, symbol: str) -> dict:
        entry = current_strategy(self.strategy_id)
        self.execution.validate_sources(entry.provides)
        inactive = set()
        if self.strategy_id == "rsi_momentum" and self.execution.take_profit.mode != "strategy":
            inactive.add("target_multiple")
            if self.execution.stop_loss.mode != "strategy":
                inactive.add("atr_stop_multiple")
        parameters = {k: v for k, v in self.parameters.items() if k not in inactive}
        strategy, resolved = build_strategy(
            StrategyConfig(self.strategy_id, parameters, self.strategy_version), entry
        )
        validate_session_timeframes(strategy, self.timeframe, 0)
        required = required_inputs(strategy, symbol)
        if self.inputs.keys() - set(required):
            raise ValueError("Check the additional inputs for this strategy.")
        return {
            "required_inputs": required,
            "name": self.name.strip(),
            "instrument_id": self.instrument_id,
            "configuration": {
                "symbol": symbol,
                "inputs": {name: source.model_dump() for name, source in self.inputs.items()},
                "timeframe": self.timeframe,
                "additional_inputs": required,
                "strategy_id": entry.strategy_id,
                "strategy_version": entry.strategy_version,
                "display_name": entry.display_name or entry.strategy_id,
                "parameters": {k: v for k, v in resolved.parameters.items() if k not in inactive},
                "parameter_labels": parameter_labels(entry),
                "execution": self.execution.model_dump(),
                "execution_mode": entry.execution_mode,
                "requires_native_take_profit_tiers": bool(
                    strategy.metadata.get("requires_native_take_profit_tiers")
                ),
            },
        }
