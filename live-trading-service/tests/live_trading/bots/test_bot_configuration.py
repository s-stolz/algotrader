import unittest

from live_trading.bots.bot_configuration import Execution


class BotConfigurationTests(unittest.TestCase):
    def test_strategy_stop_requires_a_declared_source(self):
        execution = Execution.model_validate(
            dict(
                sizing=dict(mode="units", value="1", leverage="1"),
                stop_loss=dict(mode="strategy"),
                take_profit=dict(mode="none"),
                allowed_directions="long_only",
            )
        )
        with self.assertRaisesRegex(ValueError, "does not provide stop loss"):
            execution.validate_sources(("take_profit",))
        execution.validate_sources(("stop_loss",))
