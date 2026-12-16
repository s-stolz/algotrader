import unittest
from fractions import Fraction

from live_trading.accounts.valuation import Valuation, now_ms


class ValuationTests(unittest.TestCase):
    def test_crossed_quote_invalidates_a_previously_usable_conversion(self):
        estimate = Valuation(
            dict(currency="EUR", usedMargin="0", positions=[]),
            dict(routes={"BTCUSD": ["-EURUSD"]}, costs="0", digits=2),
        )
        timestamp = str(now_ms())
        estimate.mark("EURUSD", dict(b="1.25", a="1.26", t=timestamp))
        self.assertEqual(estimate.entry_conversion("BTCUSD"), Fraction(4, 5))
        estimate.mark("EURUSD", dict(b="1.27", a="1.26", t=timestamp))
        with self.assertRaisesRegex(ValueError, "Currency conversion unavailable"):
            estimate.entry_conversion("BTCUSD")
