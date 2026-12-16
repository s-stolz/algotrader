import unittest
from decimal import Decimal

from live_trading.accounts.valuation import Valuation, now_ms
from live_trading.execution.entry_sizing import size_entry


class SizingTests(unittest.TestCase):
    def entry(self, mode, value, stop=None):
        return size_entry(
            dict(sizing=dict(mode=mode, value=value, leverage="2")),
            target=-0.159,
            side="SELL",
            market=dict(
                tick_size="0.01",
                bid="100",
                ask="101",
                min_volume="0.10",
                max_volume="5",
                step_volume="0.05",
                conversion="0.8",
            ),
            valuation=dict(equity="200", currency="EUR", freeMargin="50"),
            stop_distance=stop,
        )

    def test_exact_unit_budgets_and_converted_exposure_round_down(self):
        for mode, value, expected in (
            ("strategy", None, ("0.15", Decimal("6"))),
            ("units", "0.14999999999999999999999999999999", ("0.10", Decimal("4"))),
            ("exposure", "16", ("0.20", Decimal("8"))),
            ("equity_exposure", "10", ("0.25", Decimal("10"))),
        ):
            with self.subTest(mode=mode):
                self.assertEqual(self.entry(mode, value), expected)

    def test_converted_risk_uses_the_broker_stop_distance(self):
        self.assertEqual(self.entry("risk", "2", "5"), ("0.50", Decimal("20")))
        self.assertEqual(self.entry("equity_risk", "2", "5"), ("1.00", Decimal("40")))
        for stop in (None, "0", "-1", "5.005"):
            with self.subTest(stop=stop), self.assertRaisesRegex(ValueError, "stop"):
                self.entry("risk", "2", stop)

    def test_invalid_or_unaffordable_quantities_are_not_substituted(self):
        for value, reason in (("0.09", "minimum"), ("5.05", "maximum"), ("1.30", "margin")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, reason):
                self.entry("units", value)

    def test_inverse_quote_preserves_exact_volume_and_margin_boundaries(self):
        view = dict(equity="10000", currency="EUR", usedMargin="0", positions=[])
        estimate = Valuation(view, dict(routes={"BTCUSD": ["-EURUSD"]}, costs="0", digits=2))
        estimate.mark("EURUSD", dict(b="1.10", a="1.11", t=str(now_ms())))
        market = dict(
            ask="110000",
            min_volume="0.01",
            max_volume="0.03",
            step_volume="0.01",
            tick_size="0.01",
            conversion=estimate.entry_conversion("BTCUSD"),
        )

        def entry(value, free="10000", mode="exposure"):
            return size_entry(
                dict(sizing=dict(mode=mode, value=value, leverage="1")),
                0,
                "BUY",
                market,
                dict(view, freeMargin=free),
                stop_distance="11000",
            )

        self.assertEqual(entry("1000", "1000"), ("0.01", 1000))
        self.assertEqual(entry("2000"), ("0.02", 2000))
        self.assertEqual(entry("1999.99999999999999999999999999"), ("0.01", 1000))
        self.assertEqual(entry("2000.00000000000000000000000001"), ("0.02", 2000))
        self.assertEqual(entry("3000", "3000.01"), ("0.03", 3000))
        self.assertEqual(entry("2", mode="equity_risk"), ("0.02", 2000))
        with self.assertRaisesRegex(ValueError, "minimum"):
            entry("999.99")
        with self.assertRaisesRegex(ValueError, "maximum"):
            entry("3000.00000000000000000000000001")
        with self.assertRaisesRegex(ValueError, "margin"):
            entry("2000", "1999.99")
