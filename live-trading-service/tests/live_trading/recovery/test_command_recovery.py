import unittest

from live_trading.recovery.command_recovery import correlated_order


class CommandRecoveryTests(unittest.TestCase):
    def test_conflicting_deal_prevents_order_attribution(self):
        command = dict(command_id="entry", order_id="42")
        view = dict(deals=[dict(clientOrderId="entry", orderId="42")])
        self.assertEqual(correlated_order(command, view), "42")
        view["deals"].append(dict(clientOrderId="entry", orderId="43"))
        self.assertIsNone(correlated_order(command, view))
