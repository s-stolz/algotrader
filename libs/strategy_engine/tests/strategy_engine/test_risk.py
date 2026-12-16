import unittest

from domain.types import ExecutionArrayBundle
from strategy_engine.risk import long_only_rule


class TestRiskTransforms(unittest.TestCase):
    def test_long_only_rule_clamps_negatives_and_validates_shape(self) -> None:
        valid = ExecutionArrayBundle(
            timestamp_ms=[1, 2, 3],
            target_quantity_by_symbol={"AAPL": [1.0, -2.0, 0.5]},
        )
        transformed = long_only_rule(valid)
        self.assertEqual(transformed.target_quantity_by_symbol["AAPL"], [1.0, 0.0, 0.5])

        invalid = ExecutionArrayBundle(
            timestamp_ms=[1, 2, 3],
            target_quantity_by_symbol={"AAPL": [1.0, 2.0]},
        )
        with self.assertRaises(ValueError):
            long_only_rule(invalid)


if __name__ == "__main__":
    unittest.main()
