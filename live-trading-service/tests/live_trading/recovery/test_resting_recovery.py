import unittest

from live_trading.recovery.resting_recovery import restore_entry


class RestingRecoveryTests(unittest.TestCase):
    def test_cancelled_entry_still_needs_its_missing_partial_fill(self):
        entry = restore_entry(
            dict(
                entry="breakout",
                signal_ms=100,
                side="BUY",
                resting=dict(action="submit"),
                quantity="1",
                command_id="entry",
                status="cancelled",
                executed_quantity="0.3",
                fills=[dict(quantity="0.1")],
            )
        )
        self.assertFalse(entry.active)
        self.assertTrue(entry.missing_fills)
        entry.outcome["fills"].append(dict(quantity="0.2"))
        self.assertFalse(entry.missing_fills)
        self.assertEqual(entry.saved["fills"], [dict(quantity="0.1")])
