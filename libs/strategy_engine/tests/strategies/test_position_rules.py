import unittest

from domain.enums import AllowedDirections, StrategySignal
from strategies.conditions import ConditionRule
from strategies.position_rules import PositionRules


class TestPositionRules(unittest.TestCase):
    def test_conflicts_and_missing_entry_inputs(self):
        rules = PositionRules(
            open_long=(ConditionRule.above("up", 0),),
            close_long=(ConditionRule.above("exit_long", 0),),
            open_short=(ConditionRule.above("down", 0),),
            close_short=(ConditionRule.above("exit_short", 0),),
        )
        for up, exit_long, down, exit_short, available, expected in (
            (1, 0, 1, 0, 1, StrategySignal.HOLD),
            (1, 1, 0, 0, 1, StrategySignal.CLOSE_LONG),
            (0, 1, 0, 1, 1, StrategySignal.FLAT),
            (0, 1, 1, 0, 1, StrategySignal.SHORT),
            (0, 1, 1, 0, 0, StrategySignal.CLOSE_LONG),
            (1, 0, 0, 1, 0, StrategySignal.CLOSE_SHORT),
        ):
            current = dict(
                up=up,
                exit_long=exit_long,
                down=down,
                exit_short=exit_short,
                indicators_available=available,
            )
            features = {key: [value] for key, value in current.items()}
            directions = AllowedDirections.LONG_AND_SHORT
            self.assertEqual(
                rules.evaluate_vectorized(features, 1, directions).tolist(), [expected]
            )
            self.assertEqual(rules.evaluate_sequential(None, current, directions), expected)
