import unittest

from live_trading.execution.resting_execution import Protection


class RestingExecutionTests(unittest.TestCase):
    def test_protection_readback_requires_both_prices_on_the_same_position(self):
        protection = Protection("42", "BUY", dict(stop="90", profit="110"))
        row = dict(id="42", instrumentId="7", side="BUY", stopLoss="90.00", takeProfit="110.0")
        self.assertTrue(protection.matches(row, "7"))
        for change in (dict(id="43"), dict(stopLoss=None), dict(takeProfit="110.01")):
            with self.subTest(change=change):
                self.assertFalse(protection.matches(dict(row, **change), "7"))
