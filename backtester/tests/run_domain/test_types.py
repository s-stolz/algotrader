import unittest
from typing import Any, cast

from domain.enums import (
    AllowedDirections,
    BacktestEngine,
    BacktestRunStatus,
    DataGranularity,
    ExitReason,
    FillTiming,
    GapPolicy,
    IntrabarExitPolicy,
    MarketEventType,
    OrderSide,
    PriceSource,
    SignalTiming,
    TradeAccountingPolicy,
    TradeDirection,
)
from domain.orders import IntrabarExecutionPolicy
from domain.risk import RoundTurnCommission, SizingPolicy
from domain.types import StrategyConfig
from run_domain.events import BarEvent, TickEvent
from run_domain.types import (
    BacktestFillRecord,
    BacktestRequest,
    BacktestRequestSnapshot,
    BacktestResult,
    BacktestRunQuery,
    BacktestRunRecord,
    BacktestTradeRecord,
    ExecutionConfig,
    Fill,
    PortfolioSnapshot,
    Trade,
)


class OrderContractTests(unittest.TestCase):
    def test_explicit_quote_required(self):
        with self.assertRaisesRegex(ValueError, "candle_quote"):
            ExecutionConfig(execution_mode="orders")

    def test_general_policy_maps_to_legacy_protection(self):
        config = ExecutionConfig(intrabar_execution_policy=IntrabarExecutionPolicy.OPTIMISTIC)
        self.assertEqual(config.intrabar_exit_policy, IntrabarExitPolicy.TAKE_PROFIT_FIRST)

    def test_snapshot_roundtrip(self):
        request = BacktestRequest(
            symbols=["TEST"],
            timeframe="M10",
            start_ms=0,
            end_ms=600_000,
            strategy=StrategyConfig("test", strategy_version=1),
            initial_capital=1000,
            execution=ExecutionConfig(
                execution_mode="orders",
                candle_quote="mid",
                spread=0.2,
                max_position_quantity=10,
                intrabar_execution_policy=IntrabarExecutionPolicy.ERROR,
            ),
        )
        self.assertEqual(BacktestRequestSnapshot.from_request(request).to_request(), request)

    def test_target_costs_roundtrip_and_exclude_mixed_commissions(self):
        fixed = RoundTurnCommission(3.5, 100000)
        config = ExecutionConfig(spread=0.0002, round_turn_commission=fixed)
        request = BacktestRequest(
            symbols=["TEST"],
            timeframe="M1",
            start_ms=0,
            end_ms=600000,
            strategy=StrategyConfig("test", strategy_version=1),
            initial_capital=1000,
            execution=config,
        )
        self.assertEqual(config.candle_quote, "mid")
        self.assertEqual(BacktestRequestSnapshot.from_request(request).to_request(), request)
        with self.assertRaisesRegex(ValueError, "one commission type"):
            ExecutionConfig(sizing=SizingPolicy(), commission_bps=1, round_turn_commission=fixed)


class TestDomainTypes(unittest.TestCase):
    def test_daily_entry_limit_requires_a_positive_integer_or_none(self) -> None:
        self.assertIsNone(ExecutionConfig().max_entries_per_day)
        self.assertEqual(ExecutionConfig(max_entries_per_day=1).max_entries_per_day, 1)
        for value in (0, -1, True, 1.5, "2"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "max_entries_per_day"),
            ):
                ExecutionConfig(max_entries_per_day=cast(Any, value))

    def test_backtest_request_defaults(self) -> None:
        request = BacktestRequest(
            symbols=["AAPL"],
            timeframe="1m",
            start_ms=1_700_000_000_000,
            end_ms=1_700_000_360_000,
            strategy=StrategyConfig(strategy_id="sma_crossover"),
            execution=ExecutionConfig(),
            initial_capital=10_000.0,
        )

        self.assertEqual(request.data_granularity, DataGranularity.BAR)
        self.assertEqual(request.engine, BacktestEngine.VECTORIZED)
        self.assertIsNone(request.exchange)
        self.assertIsNone(request.run_metadata)
        self.assertEqual(request.execution.commission_bps, 0.0)
        self.assertEqual(request.execution.slippage_bps, 0.0)
        self.assertEqual(
            request.execution.allowed_directions,
            AllowedDirections.LONG_AND_SHORT,
        )
        self.assertEqual(
            request.execution.intrabar_exit_policy,
            IntrabarExitPolicy.CONSERVATIVE,
        )

    def test_execution_config_coerces_allowed_directions_text(self) -> None:
        execution = ExecutionConfig(allowed_directions=cast(Any, "short_only"))

        self.assertEqual(execution.allowed_directions, AllowedDirections.SHORT_ONLY)

    def test_execution_config_rejects_unknown_allowed_directions(self) -> None:
        with self.assertRaisesRegex(ValueError, "allowed_directions"):
            ExecutionConfig(allowed_directions=cast(Any, "flat_only"))

    def test_execution_config_coerces_intrabar_exit_policy_text(self) -> None:
        execution = ExecutionConfig(intrabar_exit_policy=cast(Any, "take_profit_first"))

        self.assertEqual(
            execution.intrabar_exit_policy,
            IntrabarExitPolicy.TAKE_PROFIT_FIRST,
        )

    def test_execution_config_rejects_unknown_intrabar_exit_policy(self) -> None:
        with self.assertRaisesRegex(ValueError, "intrabar_exit_policy"):
            ExecutionConfig(intrabar_exit_policy=cast(Any, "optimistic"))

    def test_result_types_construct(self) -> None:
        request = BacktestRequest(
            symbols=["AAPL"],
            timeframe="1m",
            start_ms=1_700_000_000_000,
            end_ms=1_700_000_360_000,
            strategy=StrategyConfig(strategy_id="sma_crossover"),
            execution=ExecutionConfig(),
            initial_capital=10_000.0,
            exchange="NASDAQ",
            run_metadata={"label": "m0-smoke"},
        )
        fill = Fill(
            timestamp_ms=1_700_000_060_000,
            symbol="AAPL",
            quantity=1.0,
            price=101.5,
            side=OrderSide.BUY,
            fees=0.1,
        )
        trade = Trade(
            trade_id="trade-1",
            symbol="AAPL",
            trade_direction=TradeDirection.LONG,
            quantity=1.0,
            entry_timestamp_ms=1_700_000_060_000,
            entry_price=101.5,
        )
        snapshot = PortfolioSnapshot(
            timestamp_ms=1_700_000_120_000,
            cash=9_898.4,
            equity=10_001.0,
            positions={"AAPL": 1.0},
        )
        result = BacktestResult(
            request=request,
            fills=[fill],
            trades=[trade],
            equity_curve=[snapshot],
            metrics={"profit_factor": None, "return_pct": 0.01},
            diagnostics={"engine": "vectorized"},
        )

        self.assertEqual(result.request.strategy.strategy_id, "sma_crossover")
        self.assertEqual(result.fills[0].side, OrderSide.BUY)
        self.assertEqual(result.metrics["return_pct"], 0.01)
        self.assertEqual(result.trades[0].fees, 0.0)
        self.assertEqual(result.trades[0].exit_reason, ExitReason.SIGNAL)

    def test_backtest_request_round_trips_through_versioned_snapshot(self) -> None:
        request = BacktestRequest(
            symbols=["EURUSD"],
            exchange="FX",
            timeframe="M15",
            start_ms=1_714_521_600_000,
            end_ms=1_714_608_000_000,
            strategy=StrategyConfig(
                strategy_id="sma_crossover",
                parameters={
                    "fast_window": 5,
                    "slow_window": 20,
                    "quantity": 1_000.0,
                    "nested": {"enabled": True},
                },
            ),
            execution=ExecutionConfig(
                signal_timing=SignalTiming.CLOSE,
                fill_timing=FillTiming.NEXT_OPEN,
                price_source=PriceSource.OPEN,
                allow_partial_fills=False,
                allowed_directions=AllowedDirections.SHORT_ONLY,
                trade_accounting_policy=TradeAccountingPolicy.AVERAGE_COST,
                gap_policy=GapPolicy.ERROR,
                intrabar_exit_policy=IntrabarExitPolicy.TAKE_PROFIT_FIRST,
                commission_bps=1.5,
                slippage_bps=0.75,
            ),
            initial_capital=25_000.0,
            data_granularity=DataGranularity.BAR,
            run_metadata={
                "label": "exchange-preservation",
                "tags": ["smoke", "durable"],
            },
            engine=BacktestEngine.EVENT_DRIVEN,
        )

        snapshot = BacktestRequestSnapshot.from_request(request)
        restored = snapshot.to_request()

        self.assertNotIn("daily_schedule", snapshot.payload["execution"])
        self.assertNotIn("max_entries_per_day", snapshot.payload["execution"])
        self.assertIsNone(restored.execution.daily_schedule)
        self.assertEqual(snapshot.schema_version, 2)
        self.assertEqual(snapshot.payload["exchange"], "FX")
        self.assertEqual(
            snapshot.payload["strategy"]["parameters"],
            request.strategy.parameters,
        )
        self.assertEqual(snapshot.payload["execution"]["allowed_directions"], "short_only")
        self.assertNotIn("allow_short", snapshot.payload["execution"])
        self.assertEqual(snapshot.payload["execution"]["gap_policy"], "error")
        self.assertEqual(
            snapshot.payload["execution"]["intrabar_exit_policy"],
            "take_profit_first",
        )
        self.assertEqual(snapshot.payload["run_metadata"], request.run_metadata)
        self.assertEqual(restored, request)

    def test_backtest_request_snapshot_rejects_unknown_version(self) -> None:
        snapshot = BacktestRequestSnapshot(
            schema_version=99,
            payload={},
        )

        with self.assertRaisesRegex(ValueError, "Unsupported backtest request schema version"):
            snapshot.to_request()

    def test_backtest_request_snapshot_rejects_incomplete_payload(self) -> None:
        snapshot = BacktestRequestSnapshot(
            schema_version=2,
            payload={"symbols": ["EURUSD"]},
        )

        with self.assertRaisesRegex(ValueError, "missing required fields"):
            snapshot.to_request()

    def test_backtest_request_snapshot_rejects_legacy_allow_short(self) -> None:
        request = BacktestRequest(
            symbols=["EURUSD"],
            exchange="FX",
            timeframe="M1",
            start_ms=1_714_521_600_000,
            end_ms=1_714_608_000_000,
            strategy=StrategyConfig(strategy_id="sma_crossover"),
            execution=ExecutionConfig(),
            initial_capital=10_000.0,
        )
        payload = dict(BacktestRequestSnapshot.from_request(request).payload)
        payload["execution"] = {
            **payload["execution"],
            "allow_short": True,
        }

        snapshot = BacktestRequestSnapshot(schema_version=2, payload=payload)

        with self.assertRaisesRegex(ValueError, "unknown fields: allow_short"):
            snapshot.to_request()

    def test_durable_run_contract_types_construct(self) -> None:
        request = BacktestRequest(
            symbols=["EURUSD"],
            exchange="FX",
            timeframe="M1",
            start_ms=1_714_521_600_000,
            end_ms=1_714_608_000_000,
            strategy=StrategyConfig(strategy_id="sma_crossover"),
            execution=ExecutionConfig(),
            initial_capital=10_000.0,
        )
        fill = BacktestFillRecord(
            run_id="run-1",
            sequence=0,
            timestamp_ms=1_714_522_500_000,
            symbol="EURUSD",
            side=OrderSide.BUY,
            quantity=1_000.0,
            price=1.0715,
            fees=0.15,
        )
        trade = BacktestTradeRecord(
            run_id="run-1",
            sequence=0,
            trade_id="trade-1",
            symbol="EURUSD",
            trade_direction=TradeDirection.LONG,
            quantity=1_000.0,
            entry_timestamp_ms=1_714_522_500_000,
            entry_price=1.0715,
            exit_timestamp_ms=1_714_526_100_000,
            exit_price=1.074,
            realized_pnl=2.5,
            fees=0.15,
            exit_reason=ExitReason.SIGNAL,
        )
        run = BacktestRunRecord(
            backtest_id="backtest-1",
            run_ordinal=0,
            run_id="run-1",
            status=BacktestRunStatus.QUEUED,
            submitted_at_ms=1_778_848_205_123,
            request_snapshot=BacktestRequestSnapshot.from_request(request),
        )
        query = BacktestRunQuery(
            status=BacktestRunStatus.QUEUED,
            symbol="EURUSD",
            timeframe="M1",
            strategy_id="sma_crossover",
            engine=BacktestEngine.VECTORIZED,
            submitted_from_ms=1_778_800_000_000,
            submitted_to_ms=1_778_900_000_000,
        )

        self.assertEqual(run.status, BacktestRunStatus.QUEUED)
        self.assertEqual(run.request_snapshot.to_request(), request)
        self.assertEqual(fill.side, OrderSide.BUY)
        self.assertEqual(trade.trade_direction, TradeDirection.LONG)
        self.assertEqual(trade.exit_reason, ExitReason.SIGNAL)
        self.assertEqual(query.engine, BacktestEngine.VECTORIZED)

    def test_event_types_construct(self) -> None:
        bar_event = BarEvent(
            timestamp_ms=1_700_000_000_000,
            symbol="AAPL",
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=10_000.0,
        )
        tick_event = TickEvent(
            timestamp_ms=1_700_000_000_500,
            symbol="AAPL",
            bid=100.45,
            ask=100.55,
            last=100.5,
            size=100.0,
        )

        self.assertEqual(bar_event.event_type, MarketEventType.BAR)
        self.assertEqual(tick_event.event_type, MarketEventType.TICK)

    def test_execution_config_rejects_negative_cost_inputs(self) -> None:
        with self.assertRaises(ValueError):
            ExecutionConfig(commission_bps=-1.0)

        with self.assertRaises(ValueError):
            ExecutionConfig(slippage_bps=-0.5)

    def test_execution_config_rejects_non_finite_cost_inputs(self) -> None:
        with self.assertRaises(ValueError):
            ExecutionConfig(commission_bps=float("nan"))

        with self.assertRaises(ValueError):
            ExecutionConfig(slippage_bps=float("nan"))

        with self.assertRaises(ValueError):
            ExecutionConfig(commission_bps=float("inf"))

        with self.assertRaises(ValueError):
            ExecutionConfig(slippage_bps=float("-inf"))


if __name__ == "__main__":
    unittest.main()
