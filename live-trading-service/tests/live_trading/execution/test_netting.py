import unittest
from types import SimpleNamespace

from live_trading.execution.netting import Netting


class NettingTests(unittest.TestCase):
    def test_only_external_orders_on_the_traded_instrument_block_entry(self):
        orders = [dict(id="1", instrumentId="8")]
        book = SimpleNamespace(view=dict(deals=[], positions=[], orders=orders))
        netting = Netting("7", book.view)
        self.assertEqual(netting.observe(book, [], {}, False), ("", False))
        orders.append(dict(id="2", instrumentId="7"))
        self.assertEqual(
            netting.observe(book, [], {}, False), ("Waiting for external orders to clear", False)
        )
        command = dict(command_id="entry", order_id="2")
        self.assertEqual(netting.observe(book, [command], {}, False), ("", False))
