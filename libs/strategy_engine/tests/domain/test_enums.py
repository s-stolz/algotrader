import unittest

from domain.enums import (
    AllowedDirections,
    BacktestEngine,
    ExitReason,
    IntrabarExitPolicy,
    TradeDirection,
)


class TestDomainEnums(unittest.TestCase):
    def test_allowed_directions_values_are_explicit(self) -> None:
        self.assertEqual(AllowedDirections.LONG_ONLY.value, "long_only")
        self.assertEqual(AllowedDirections.SHORT_ONLY.value, "short_only")
        self.assertEqual(AllowedDirections.LONG_AND_SHORT.value, "long_and_short")

    def test_backtest_engine_values_are_explicit(self) -> None:
        self.assertEqual(BacktestEngine.VECTORIZED.value, "vectorized")
        self.assertEqual(BacktestEngine.EVENT_DRIVEN.value, "event_driven")

    def test_exit_reason_values_are_explicit(self) -> None:
        self.assertEqual(ExitReason.SIGNAL.value, "signal")
        self.assertEqual(ExitReason.STOP_LOSS.value, "stop_loss")
        self.assertEqual(ExitReason.TAKE_PROFIT.value, "take_profit")

    def test_trade_direction_values_are_explicit(self) -> None:
        self.assertEqual(TradeDirection.LONG.value, "long")
        self.assertEqual(TradeDirection.SHORT.value, "short")

    def test_intrabar_exit_policy_values_are_explicit(self) -> None:
        self.assertEqual(IntrabarExitPolicy.CONSERVATIVE.value, "conservative")
        self.assertEqual(IntrabarExitPolicy.STOP_FIRST.value, "stop_first")
        self.assertEqual(IntrabarExitPolicy.TAKE_PROFIT_FIRST.value, "take_profit_first")
        self.assertEqual(IntrabarExitPolicy.ERROR.value, "error")
