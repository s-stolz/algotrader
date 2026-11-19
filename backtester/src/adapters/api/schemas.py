"""FastAPI request and response schemas for durable backtest runs."""

from __future__ import annotations

import re
from typing import Any, Literal

from app.backtest_definitions import BacktestDefinition
from domain.enums import (
    AllowedDirections,
    BacktestEngine,
    DataGranularity,
    FillTiming,
    GapPolicy,
    IntrabarExitPolicy,
    PriceSource,
    SignalTiming,
    TradeAccountingPolicy,
)
from domain.experiment_names import normalize_experiment_name
from domain.metrics import validate_profit_factor
from domain.orders import IntrabarExecutionPolicy
from domain.risk import ProtectionSetting, RoundTurnCommission, SizingPolicy
from domain.schedule import DailyTradingSchedule
from domain.types import (
    BacktestFillRecord,
    BacktestRequest,
    BacktestRunRecord,
    BacktestTradeRecord,
    ExecutionConfig,
    StrategyConfig,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

_PUBLIC_ERROR_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,100}$")
_EXCEPTION_DETAIL_PATTERN = re.compile(r"(?:^|\s)[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):")


class ApiContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class QueueActiveRunSchema(ApiContractModel):
    run_id: str
    started_at_ms: int
    backtest_id: str
    run_ordinal: int


class QueueEntrySchema(ApiContractModel):
    backtest_id: str
    submitted_at_ms: int
    estimated_position: int
    next_run_ordinal: int
    outcome_counts: dict[str, int]


class QueueFaultSchema(ApiContractModel):
    code: str
    message: str


class BacktestQueueSnapshotSchema(ApiContractModel):
    snapshot_at_ms: int
    active_run: QueueActiveRunSchema | None
    last_heartbeat_ms: int | None
    availability: Literal["healthy", "stale", "unavailable", "faulted"]
    stale_after_ms: int
    operational_faults: list[QueueFaultSchema]
    queued: list[QueueEntrySchema]


class StrategyRequestSchema(ApiContractModel):
    strategy_id: str
    strategy_version: StrictInt = Field(gt=0)
    parameters: dict[str, Any] = Field(default_factory=dict)


class BacktestStrategySelectionSchema(ApiContractModel):
    strategy_id: str
    strategy_version: StrictInt = Field(gt=0)


class DailyTradingScheduleRequestSchema(ApiContractModel):
    entry_start_minute_utc: StrictInt = Field(ge=0, lt=1440)
    last_entry_minute_utc: StrictInt = Field(ge=0, lt=1440)
    exit_minute_utc: StrictInt = Field(ge=0, lt=1440)

    @model_validator(mode="after")
    def validate_boundaries(self) -> "DailyTradingScheduleRequestSchema":
        DailyTradingSchedule(**self.model_dump())
        return self


class SizingSchema(ApiContractModel):
    mode: Literal["strategy", "units", "exposure", "equity_exposure", "risk", "equity_risk"] = (
        "strategy"
    )
    value: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    leverage: float = Field(default=1, ge=1, allow_inf_nan=False)

    @model_serializer(mode="wrap")
    def serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        payload = handler(self)
        if self.value is None:
            payload.pop("value", None)
        return payload


class ProtectionSchema(ApiContractModel):
    mode: Literal["none", "strategy", "percent", "distance", "ticks"] = "strategy"
    value: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_serializer(mode="wrap")
    def serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        payload = handler(self)
        if self.value is None:
            payload.pop("value", None)
        return payload


class InstrumentSchema(ApiContractModel):
    symbol_id: StrictInt = Field(gt=0)
    settlement_currency: str = Field(min_length=1)
    contract_multiplier: float = Field(gt=0, allow_inf_nan=False)
    minimum_quantity: float = Field(gt=0, allow_inf_nan=False)
    quantity_step: float = Field(gt=0, allow_inf_nan=False)
    min_move: float = Field(gt=0, allow_inf_nan=False)


class RoundTurnCommissionSchema(ApiContractModel):
    rate: float = Field(gt=0)
    units_per_lot: float = Field(default=1.0, gt=0)


class ExecutionRequestSchema(ApiContractModel):
    sizing: SizingSchema | None = None
    stop_loss: ProtectionSchema | None = None
    take_profit: ProtectionSchema | None = None
    signal_timing: Literal["close"] = "close"
    fill_timing: Literal["next_open"] = "next_open"
    price_source: Literal["open", "close"] = "open"
    allow_partial_fills: bool = False
    allowed_directions: Literal["long_only", "short_only", "long_and_short"] = "long_and_short"
    trade_accounting_policy: Literal["average_cost"] = "average_cost"
    gap_policy: Literal["expire", "skip", "error"] = "skip"
    intrabar_exit_policy: Literal[
        "conservative",
        "stop_first",
        "take_profit_first",
        "error",
    ] = "conservative"
    round_turn_commission: RoundTurnCommissionSchema | None = None
    commission_bps: float = Field(default=0.0, ge=0.0)
    slippage_bps: float = Field(default=0.0, ge=0.0)
    daily_schedule: DailyTradingScheduleRequestSchema | None = None
    max_entries_per_day: StrictInt | None = Field(default=None, gt=0)
    execution_mode: Literal["targets", "orders"] = "targets"
    intrabar_execution_policy: Literal["conservative", "optimistic", "error"] | None = None
    spread: float = Field(default=0.0, ge=0.0)
    candle_quote: Literal["bid", "ask", "mid"] | None = None
    max_position_quantity: float | None = Field(default=None, gt=0)

    @model_serializer(mode="wrap")
    def serialize_execution(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        value = handler(self)
        for key in (
            "sizing",
            "stop_loss",
            "take_profit",
            "execution_mode",
            "spread",
            "round_turn_commission",
            "candle_quote",
            "max_position_quantity",
            "intrabar_execution_policy",
        ):
            if key not in self.model_fields_set:
                value.pop(key, None)
        return value


class BacktestRunRequestSchema(ApiContractModel):
    symbols: list[str]
    exchange: str | None = None
    timeframe: str
    start_ms: StrictInt
    end_ms: StrictInt
    engine: Literal["vectorized", "event_driven"] = "vectorized"
    data_granularity: Literal["bar", "tick"] = "bar"
    initial_capital: float = Field(default=10_000.0, gt=0.0)
    strategy: StrategyRequestSchema
    execution: ExecutionRequestSchema = Field(default_factory=ExecutionRequestSchema)
    run_metadata: dict[str, Any] | None = None

    @field_validator("run_metadata")
    @classmethod
    def reject_metadata_names(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and ("name" in value or "label" in value):
            raise ValueError("Use the top-level experiment name instead of metadata name/label")
        return value

    def to_domain(self) -> BacktestRequest:
        execution = self.execution
        return BacktestRequest(
            symbols=list(self.symbols),
            exchange=self.exchange,
            timeframe=self.timeframe,
            start_ms=self.start_ms,
            end_ms=self.end_ms,
            engine=BacktestEngine(self.engine),
            data_granularity=DataGranularity(self.data_granularity),
            initial_capital=self.initial_capital,
            strategy=StrategyConfig(
                strategy_id=self.strategy.strategy_id,
                parameters=dict(self.strategy.parameters),
                strategy_version=self.strategy.strategy_version,
            ),
            execution=ExecutionConfig(
                sizing=SizingPolicy(**execution.sizing.model_dump()) if execution.sizing else None,
                stop_loss=(
                    ProtectionSetting(**execution.stop_loss.model_dump())
                    if execution.stop_loss
                    else None
                ),
                take_profit=(
                    ProtectionSetting(**execution.take_profit.model_dump())
                    if execution.take_profit
                    else None
                ),
                signal_timing=SignalTiming(execution.signal_timing),
                fill_timing=FillTiming(execution.fill_timing),
                price_source=PriceSource(execution.price_source),
                allow_partial_fills=execution.allow_partial_fills,
                allowed_directions=AllowedDirections(execution.allowed_directions),
                trade_accounting_policy=TradeAccountingPolicy(execution.trade_accounting_policy),
                gap_policy=GapPolicy(execution.gap_policy),
                intrabar_exit_policy=IntrabarExitPolicy(execution.intrabar_exit_policy),
                commission_bps=execution.commission_bps,
                round_turn_commission=(
                    RoundTurnCommission(**execution.round_turn_commission.model_dump())
                    if execution.round_turn_commission
                    else None
                ),
                slippage_bps=execution.slippage_bps,
                execution_mode=execution.execution_mode,
                intrabar_execution_policy=(
                    IntrabarExecutionPolicy(execution.intrabar_execution_policy)
                    if execution.intrabar_execution_policy is not None
                    else None
                ),
                spread=execution.spread,
                candle_quote=execution.candle_quote,
                max_position_quantity=execution.max_position_quantity,
                max_entries_per_day=execution.max_entries_per_day,
                daily_schedule=(
                    DailyTradingSchedule(**execution.daily_schedule.model_dump())
                    if execution.daily_schedule is not None
                    else None
                ),
            ),
            run_metadata=(dict(self.run_metadata) if self.run_metadata is not None else None),
        )


class ExperimentNameSchema(ApiContractModel):
    name: str | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return normalize_experiment_name(value)


class BacktestNameResponseSchema(ExperimentNameSchema):
    backtest_id: str


class ExperimentNameUpdateSchema(ApiContractModel):
    name: str | None

    _normalize_name = field_validator("name")(ExperimentNameSchema.normalize_name.__func__)


class BacktestPreviewRequestSchema(ApiContractModel):
    markets: list[StrictInt] = Field(min_length=1)
    timeframes: list[str] = Field(min_length=1)
    start_ms: StrictInt
    end_ms: StrictInt
    engine: Literal["vectorized", "event_driven"] = "vectorized"
    data_granularity: Literal["bar", "tick"] = "bar"
    initial_capital: float = Field(default=10_000.0, gt=0.0)
    strategy: BacktestStrategySelectionSchema
    execution: ExecutionRequestSchema = Field(default_factory=ExecutionRequestSchema)
    run_metadata: dict[str, Any] | None = None
    parameter_axes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    daily_schedules: list[DailyTradingScheduleRequestSchema] | None = Field(
        default=None, min_length=1
    )
    allowed_directions: list[Literal["long_only", "short_only", "long_and_short"]] = Field(
        min_length=1
    )

    _reject_metadata_names = field_validator("run_metadata")(
        BacktestRunRequestSchema.reject_metadata_names.__func__
    )

    def to_definition(self) -> BacktestDefinition:
        shared_fields = self.model_dump(
            exclude={
                "markets",
                "timeframes",
                "parameter_axes",
                "allowed_directions",
                "daily_schedules",
            }
        )
        shared_fields["execution"]["sizing"] = shared_fields["execution"].get("sizing") or {}
        shared_fields["symbols"] = ["_preview_"]
        shared_fields["timeframe"] = "M1"
        shared = BacktestRunRequestSchema.model_validate(shared_fields).to_domain()
        return BacktestDefinition(
            shared_request=shared,
            market_ids=tuple(self.markets),
            timeframes=tuple(self.timeframes),
            parameters=self.parameter_axes,
            allowed_directions=tuple(self.allowed_directions),
            daily_schedules=(
                tuple(
                    DailyTradingSchedule(**schedule.model_dump())
                    for schedule in self.daily_schedules
                )
                if self.daily_schedules is not None
                else None
            ),
        )


class BacktestSubmissionRequestSchema(BacktestPreviewRequestSchema, ExperimentNameSchema):
    submission_id: str = Field(min_length=1, max_length=36)

    def to_definition(self) -> BacktestDefinition:
        return BacktestPreviewRequestSchema.model_validate(
            self.model_dump(exclude={"submission_id", "name"})
        ).to_definition()


class StoredStrategyRequestSchema(ApiContractModel):
    strategy_id: str
    strategy_version: StrictInt | None = Field(default=None, gt=0)
    parameters: dict[str, Any] = Field(default_factory=dict)


class StoredBacktestRequestSchema(BacktestRunRequestSchema):
    instrument: InstrumentSchema | None = None
    strategy: StoredStrategyRequestSchema
    market_min_move: float | None = Field(default=None, gt=0)


class BacktestFillResponseSchema(ApiContractModel):
    sequence: int
    timestamp_ms: int
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float
    price: float
    fees: float
    exit_reason: Literal["signal", "stop_loss", "take_profit", "account_depleted"] | None = None

    @classmethod
    def from_domain(cls, fill: BacktestFillRecord) -> "BacktestFillResponseSchema":
        return cls(
            sequence=fill.sequence,
            timestamp_ms=fill.timestamp_ms,
            symbol=fill.symbol,
            side=fill.side.value,
            quantity=fill.quantity,
            price=fill.price,
            fees=fill.fees,
            exit_reason=(fill.exit_reason.value if fill.exit_reason is not None else None),
        )


class BacktestTradeResponseSchema(ApiContractModel):
    sequence: int
    trade_id: str
    symbol: str
    trade_direction: Literal["long", "short"]
    quantity: float
    entry_timestamp_ms: int
    entry_price: float
    exit_timestamp_ms: int
    exit_price: float
    realized_pnl: float
    fees: float
    exit_reason: Literal["signal", "stop_loss", "take_profit", "account_depleted"]
    stop_loss_price: float | None = None
    take_profit_price: float | None = None

    @classmethod
    def from_domain(cls, trade: BacktestTradeRecord) -> "BacktestTradeResponseSchema":
        return cls(
            sequence=trade.sequence,
            trade_id=trade.trade_id,
            symbol=trade.symbol,
            trade_direction=trade.trade_direction.value,
            quantity=trade.quantity,
            entry_timestamp_ms=trade.entry_timestamp_ms,
            entry_price=trade.entry_price,
            exit_timestamp_ms=trade.exit_timestamp_ms,
            exit_price=trade.exit_price,
            realized_pnl=trade.realized_pnl,
            fees=trade.fees,
            exit_reason=trade.exit_reason.value,
            stop_loss_price=trade.stop_loss_price,
            take_profit_price=trade.take_profit_price,
        )


class BacktestRunResponseSchema(ApiContractModel):
    run_id: str
    backtest_id: str
    run_ordinal: int
    status: Literal["queued", "running", "cancelling", "succeeded", "failed", "cancelled"]
    submitted_at_ms: int
    started_at_ms: int | None = None
    completed_at_ms: int | None = None
    cancel_requested_at_ms: int | None = None
    cancellation_source: str | None = None
    cancellation_reason: str | None = None
    request_schema_version: int
    request: StoredBacktestRequestSchema
    result_schema_version: int | None = None
    metrics: dict[str, Any] | None = None
    diagnostics: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None

    @model_validator(mode="after")
    def validate_saved_metrics(self) -> "BacktestRunResponseSchema":
        if self.metrics is not None:
            validate_profit_factor(self.metrics)
        elif self.status == "succeeded":
            raise ValueError("successful Run requires metrics.profit_factor")
        return self

    @classmethod
    def from_domain(
        cls, run: BacktestRunRecord, *, include_diagnostics: bool = True
    ) -> "BacktestRunResponseSchema":
        payload: dict[str, Any] = {
            "run_id": run.run_id,
            "status": run.status.value,
            "submitted_at_ms": run.submitted_at_ms,
            "request_schema_version": run.request_snapshot.schema_version,
            "request": dict(run.request_snapshot.payload),
            "backtest_id": run.backtest_id,
            "run_ordinal": run.run_ordinal,
        }

        if run.status.value in {"running", "cancelling", "succeeded", "failed", "cancelled"}:
            payload["started_at_ms"] = run.started_at_ms
        if run.status.value in {"succeeded", "failed", "cancelled"}:
            payload["completed_at_ms"] = run.completed_at_ms
        if run.cancel_requested_at_ms is not None:
            payload["cancel_requested_at_ms"] = run.cancel_requested_at_ms
            payload["cancellation_source"] = run.cancellation_source
            payload["cancellation_reason"] = run.cancellation_reason

        if run.status.value == "succeeded":
            if (
                run.result_schema_version is None
                or run.metrics is None
                or (include_diagnostics and run.diagnostics is None)
            ):
                raise ValueError("Succeeded backtest run is missing result artifacts")
            payload["result_schema_version"] = run.result_schema_version
            payload["metrics"] = dict(run.metrics)
            if include_diagnostics:
                assert run.diagnostics is not None
                payload["diagnostics"] = dict(run.diagnostics)
        elif run.status.value == "failed":
            payload["error_code"] = _public_error_code(run.error_code)
            payload["error_message"] = _public_error_message(run.error_message)

        return cls.model_validate(payload)


def _public_error_code(error_code: str | None) -> str:
    value = (error_code or "").strip()
    if not _PUBLIC_ERROR_CODE_PATTERN.fullmatch(value):
        return "backtest_failed"
    return value


def _public_error_message(error_message: str | None) -> str:
    value = (error_message or "").strip()
    if not value:
        return "Backtest execution failed"
    if "\n" in value or "traceback" in value.lower() or _EXCEPTION_DETAIL_PATTERN.search(value):
        return "Backtest execution failed"
    return value[:500]
