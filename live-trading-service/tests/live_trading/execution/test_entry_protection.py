import unittest

from domain.orders import OrderProtection
from live_trading.execution.entry_protection import entry_distances, protection_warning


class EntryProtectionTests(unittest.TestCase):
    def test_setup_overrides_each_leg_without_rebasing_the_other(self):
        strategy = OrderProtection(stop_loss_distance=1.4696, take_profit_distance=2.9392)

        def resolve(stop, target):
            settings = dict(stop_loss=stop, take_profit=target)
            return entry_distances(settings, strategy, dict(tick_size="0.01"))

        supplied = dict(mode="strategy")
        self.assertEqual(
            resolve(dict(mode="ticks", value="12"), supplied),
            dict(stop_distance="0.12", target_distance="2.94"),
        )
        self.assertEqual(
            resolve(supplied, dict(mode="distance", value="4.015")),
            dict(stop_distance="1.47", target_distance="4.02"),
        )
        self.assertEqual(resolve(dict(mode="none"), supplied), dict(target_distance="2.94"))
        with self.assertRaises(ValueError):
            resolve(supplied, dict(mode="distance", value="0.001"))

    def test_short_readback_distinguishes_changed_and_unconfirmed_prices(self):
        command = dict(stop_distance="1.49", target_distance="2.98")
        row = dict(side="SELL", price="106.50", stopLoss="107.99", takeProfit="103.52")
        self.assertEqual(protection_warning(row, command), "")
        changed = dict(row, stopLoss="108.00", takeProfit=None)
        warning = protection_warning(changed, command)
        self.assertIn("Stop-loss differs", warning)
        self.assertIn("Take-profit missing", warning)

    def test_amended_short_stop_preserves_the_fill_relative_target(self):
        command = dict(stop_distance="1.49", target_distance="2.98")
        amended = dict(stopLoss="107")
        row = dict(side="SELL", price="106.50", stopLoss="107.00", takeProfit="103.52")
        self.assertEqual(protection_warning(row, command, amended), "")
        changed = dict(row, stopLoss=None, takeProfit="103.51")
        warning = protection_warning(changed, command, amended)
        self.assertIn("Stop-loss missing", warning)
        self.assertIn("Take-profit differs from requested price 103.52", warning)
