import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from demo_execution import DemoExecution, supported
from domain.enums import StrategySignal
from valuation import Valuation

NOW = 1_750_000_000_000


class EntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("demo_execution.time")).time_ns.return_value = NOW * 1_000_000
        self.enterContext(patch("valuation.now_ms", return_value=NOW))
        self.view: dict = dict(
            permission="Trading",
            mode="HEDGED",
            currency="EUR",
            balance="95",
            usedMargin="90",
            positions=[dict(id="8", instrumentId="3", quantity="1", side="BUY", price="50")],
            deals=[],
        )
        self.estimate = Valuation(
            self.view, dict(costs="0", digits=2, routes={"7": ["-9"], "3": []})
        )
        self.estimate.mark("3", dict(b="55", a="56", t=str(NOW)))
        self.estimate.mark("9", dict(b="1.25", a="1.26", t=str(NOW)))
        self.estimate.update()
        self.market = dict(
            bid="99", ask="100", min_volume="0.05", max_volume="10", step_volume="0.05"
        )
        self.intents = []
        self.sent = []
        self.margin = "5"
        self.size = dict(mode="equity_exposure", value="10", leverage="1")
        self.runtime = SimpleNamespace(
            current_view=lambda: self.view,
            generation=1,
            book=SimpleNamespace(estimate=self.estimate),
            listeners=set(),
            manual_closes=set(),
            closing=False,
            demo_tasks={},
            stopped_commands=Mock(),
        )
        self.run_state = Mock(
            stopped=False, runtime=self.runtime, url="/run", run={"execution_id": "1"}
        )
        directory = SimpleNamespace(broker_url="/broker", request=self.request)
        self.settings = dict(
            sizing=self.size, stop_loss=dict(mode="none"), take_profit=dict(mode="none")
        )
        bot = dict(instrument_id="7", configuration=dict(execution=self.settings))
        self.demo = DemoExecution(directory, bot, "42", None)

    async def request(self, method, url, json, **kwargs):
        if url == "/broker/accounts/demo-orders":
            if json.get("sizing_check") == "market":
                return dict(self.market)
            if json.get("sizing_check") == "margin":
                return dict(margin=self.margin)
            self.sent.append(json)
        elif method == "POST":
            self.intents.append(json)
        return dict(status="pending")

    def signal(self, boundary):
        self.demo.decide(
            SimpleNamespace(
                boundary_ms=boundary, signal=StrategySignal.LONG, target_quantity=1, protection=None
            )
        )

    async def test_risk_uses_the_same_protection_as_the_intent_and_order(self):
        self.market["tick_size"] = "0.01"
        self.size.update(mode="equity_risk", value="0.16")
        self.settings.update(
            stop_loss=dict(mode="ticks", value="200"), take_profit=dict(mode="distance", value="4")
        )
        config = dict(
            symbol="BTCUSD",
            timeframe="M5",
            strategy_id="sma_crossover",
            strategy_version=2,
            execution=self.settings,
        )
        self.assertTrue(supported(dict(environment="demo", configuration=config)))
        await self.decide()
        for request in (self.sent[0], self.intents[0]):
            self.assertEqual(request["quantity"], "0.10")
            self.assertEqual(request["stop_distance"], "2.00")
            self.assertEqual(request["target_distance"], "4.00")
        self.assertEqual(self.intents[0]["equity"], "100.00")

    async def decide(self, boundary=NOW):
        self.demo.start(self.run_state)
        assert self.demo.task is not None
        self.addCleanup(self.demo.task.cancel)
        self.signal(boundary)
        await asyncio.sleep(0)

    async def test_external_profit_and_conversion_are_frozen_at_decision(self):
        self.demo.start(self.run_state)
        assert self.demo.task is not None
        self.addCleanup(self.demo.task.cancel)
        self.signal(NOW)
        self.view.update(equity="200", freeMargin="110", time=NOW + 1)
        self.estimate.mark("9", dict(b="2", a="2.01", t=str(NOW + 1)))
        await asyncio.sleep(0)
        self.assertEqual(self.sent[0]["quantity"], "0.10")
        self.assertEqual(self.intents[0]["quantity"], self.sent[0]["quantity"])
        self.assertEqual(self.intents[0]["equity"], "100.00")
        self.assertEqual(self.intents[0]["valuation_ms"], NOW)

    async def test_expired_signal_is_consumed(self):
        await self.decide(NOW - 30001)
        self.assertFalse(self.sent)
        self.run_state.status.assert_called_with("Entry expired")

    async def test_external_exposure_leaves_too_little_margin(self):
        self.margin = "10.01"
        await self.decide()
        self.assertFalse(self.sent)
        self.run_state.status.assert_called_with("Insufficient free margin for this entry")

    async def test_stale_entry_never_replays_when_the_estimate_recovers(self):
        self.view.update(stale=True)
        await self.decide()
        self.view.update(stale=False)
        self.demo.account_changed()
        await asyncio.sleep(0)
        self.assertFalse(self.sent)
        self.run_state.status.assert_called_with("Entry expired. Account valuation unavailable")

    async def test_stale_equity_does_not_prevent_closing_remaining_exposure(self):
        self.view.update(stale=True, freeMargin=None)
        self.view["positions"].append(dict(id="9", instrumentId="7", quantity="0.05", side="SELL"))
        self.demo.owned.add("9")
        self.demo.entries["9"] = dict(side="SELL", fills=[dict(quantity="0.05")])
        await self.decide()
        self.assertEqual(self.sent[0]["close_id"], "9")
        self.assertEqual(self.sent[0]["quantity"], "0.05")
        self.assertNotIn("equity", self.intents[0])

    async def test_unrepresentable_protection_explains_precision_failure(self):
        self.market["tick_size"] = "0.01"
        self.settings["stop_loss"] = dict(mode="distance", value="1e30")
        await self.decide()
        self.assertFalse(self.sent or self.intents)
        self.run_state.status.assert_called_with(
            "Check entry size and protection against broker precision"
        )
