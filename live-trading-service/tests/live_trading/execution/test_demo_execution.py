import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from domain.enums import StrategySignal
from domain.schedule import DAY_MS, MINUTE_MS
from live_trading.accounts.valuation import Valuation
from live_trading.execution.demo_execution import DemoExecution, supported
from live_trading.execution.netting import Netting
from strategy_engine.evaluation import TargetDecision

NOW = 1_750_000_000_000


class EntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(
            patch("live_trading.execution.demo_execution.time")
        ).time_ns.return_value = (NOW * 1_000_000)
        self.enterContext(patch("live_trading.accounts.valuation.now_ms", return_value=NOW))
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
            stopped=False, runtime=self.runtime, url="/run", run={"execution_id": 1}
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
        elif "fill" in json:
            return dict(status="filled")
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

    def start_netted(self):
        self.enterContext(
            patch("live_trading.execution.demo_execution.VERIFIED_NETTED", {("42", "7")})
        )
        self.view.update(mode="NETTED", orders=[])
        self.runtime.netting_listeners = set()
        self.runtime.book = SimpleNamespace(
            view=self.view,
            estimate=self.estimate,
            updated={},
            observed={},
            terminal=set(),
            snapshot_time=NOW - 100,
        )
        self.demo.netting = Netting("7", self.view)
        self.demo.start(self.run_state)
        assert self.demo.task is not None
        self.addCleanup(self.demo.task.cancel)

    async def open_netted_buy(self):
        self.start_netted()
        self.signal(NOW - 30)
        await asyncio.sleep(0)
        buy = dict(
            id="55",
            instrumentId="7",
            orderId="10",
            positionId="35",
            side="BUY",
            quantity="0.10",
            price="100",
            time=NOW - 25,
        )
        self.view["deals"].append(dict(buy, clientOrderId=self.sent[0]["command_id"]))
        self.view["positions"].append(dict(buy, id="35"))
        self.demo.account_changed()
        await asyncio.sleep(0)
        return buy

    async def reverse_netted_buy(self, events, order_id: str | None = "11"):
        buy = await self.open_netted_buy()
        response = asyncio.Event()

        async def broker_request(method, url, json, **kwargs):
            result = await self.request(method, url, json, **kwargs)
            if url == "/broker/accounts/demo-orders" and json.get("close_id"):
                await response.wait()
                return dict(status="pending", order_id=order_id)
            return result

        self.demo.directory.request = broker_request
        self.demo.decide(TargetDecision(NOW - 20, StrategySignal.SHORT, -1))
        await asyncio.sleep(0)
        key = ("positions", "35")
        for event in events:
            self.assertEqual([r["close_id"] for r in self.sent], [None, "35"])
            if event == "response":
                response.set()
            elif event == "deal":
                deal = dict(buy, id="56", side="SELL", orderId="11", time=NOW - 10)
                self.view["deals"].insert(0, deal)
                self.runtime.book.updated[key] = NOW - 10
            elif event == "flat":
                self.view["positions"].pop()
                self.runtime.book.terminal.add(key)
            elif event == "external":
                self.clear_external_order()
            elif event == "expire":
                self.enterContext(
                    patch("live_trading.execution.demo_execution.time")
                ).time_ns.return_value = (NOW + MINUTE_MS) * 1_000_000
            self.demo.account_changed()
            await asyncio.sleep(0)

    async def check_netted_reversal(self, *events):
        await self.reverse_netted_buy(events)
        self.assertEqual([r["side"] for r in self.sent], ["BUY", "SELL", "SELL"])
        self.assertIsNone(self.sent[-1]["close_id"])

    async def test_netted_reversal_waits_for_position_after_close_fill(self):
        await self.check_netted_reversal("response", "deal", "flat")

    async def test_netted_reversal_waits_for_close_response_after_fill(self):
        await self.check_netted_reversal("deal", "flat", "response")

    async def test_netted_reversal_correlates_close_before_position_update(self):
        await self.check_netted_reversal("deal", "response", "flat")

    async def test_netted_reversal_waits_for_fill_after_flat(self):
        await self.check_netted_reversal("response", "flat", "deal")

    async def test_netted_reversal_waits_for_response_after_flat_then_fill(self):
        await self.check_netted_reversal("flat", "deal", "response")

    async def test_netted_reversal_waits_for_fill_after_flat_then_response(self):
        await self.check_netted_reversal("flat", "response", "deal")

    async def test_netted_mismatched_close_response_hands_off(self):
        await self.reverse_netted_buy(["deal", "flat", "response"], order_id="90")
        self.assertIn("Manual", self.run_state.status.call_args.args[0])
        self.assertEqual(len(self.intents), 2)

    async def test_netted_uncorrelated_close_response_hands_off(self):
        await self.reverse_netted_buy(["deal", "flat", "response"], order_id=None)
        self.assertIn("Manual", self.run_state.status.call_args.args[0])
        self.assertEqual(len(self.intents), 2)

    async def test_netted_late_close_confirmation_expires_reversal(self):
        await self.reverse_netted_buy(["deal", "flat", "expire", "response"])
        self.assertEqual(len(self.intents), 2)

    async def test_netted_external_order_during_close_consumes_reversal(self):
        await self.reverse_netted_buy(["response", "deal", "external", "flat"])
        self.assertEqual(len(self.intents), 2)

    async def test_netted_external_flatten_consumes_queued_reversal(self):
        buy = await self.open_netted_buy()
        self.demo.decide(
            SimpleNamespace(
                boundary_ms=NOW - 20,
                signal=StrategySignal.SHORT,
                target_quantity=-1,
                protection=None,
            )
        )
        self.view["deals"].insert(0, dict(buy, id="56", side="SELL", orderId="90", time=NOW - 10))
        self.view["positions"].pop()
        self.runtime.book.terminal.add(("positions", "35"))
        self.demo.account_changed()
        await asyncio.sleep(0)
        self.assertEqual(len(self.intents), 1)
        self.signal(NOW)
        await asyncio.sleep(0)
        self.assertEqual([r["side"] for r in self.sent], ["BUY", "BUY"])

    async def test_netted_decision_delivered_after_flat_must_have_a_fresh_boundary(self):
        self.start_netted()
        self.view["positions"].append(dict(id="35", instrumentId="7", side="SELL", quantity="1"))
        self.demo.account_changed()
        self.view["positions"].pop()
        self.runtime.book.terminal.add(("positions", "35"))
        self.demo.account_changed()
        self.signal(NOW - 10)
        await asyncio.sleep(0)
        self.assertFalse(self.intents)
        self.signal(NOW)
        await asyncio.sleep(0)
        self.assertEqual([r["boundary_ms"] for r in self.sent], [NOW])

    def clear_external_order(self):
        self.view["orders"].append(
            dict(id="90", instrumentId="7", side="SELL", quantity="1", time=NOW - 20)
        )
        self.demo.account_changed()
        self.view["orders"].pop()
        self.demo.account_changed()

    async def test_netted_external_order_clearance_requires_a_fresh_signal(self):
        self.start_netted()
        self.signal(NOW - 30)
        self.clear_external_order()
        self.signal(NOW - 10)
        await asyncio.sleep(0)
        self.assertFalse(self.intents)
        self.signal(NOW)
        await asyncio.sleep(0)
        self.assertEqual([r["boundary_ms"] for r in self.sent], [NOW])

    async def test_netted_rebuild_skips_earlier_exits_after_external_order_clears(self):
        await self.open_netted_buy()
        self.clear_external_order()
        self.demo.recover_targets(NOW, [TargetDecision(NOW - 10, StrategySignal.FLAT, 0)])
        await asyncio.sleep(0)
        self.assertEqual(len(self.intents), 1)
        self.demo.decide(TargetDecision(NOW, StrategySignal.FLAT, 0))
        await asyncio.sleep(0)
        self.assertEqual([r["close_id"] for r in self.sent], [None, "35"])

    async def test_netted_delayed_margin_cannot_reuse_a_fresh_signal_after_handoff(self):
        await self.check_delayed_decision("margin")

    async def test_netted_expired_reservation_preserves_the_next_fresh_signal(self):
        await self.check_delayed_decision("reservation")

    async def check_delayed_decision(self, delay):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed_request(method, url, json, **kwargs):
            stage = "reservation" if url == "/run/commands" else json.get("sizing_check")
            if stage == delay:
                entered.set()
                await release.wait()
            return await self.request(method, url, json, **kwargs)

        self.demo.directory.request = delayed_request
        self.start_netted()
        self.signal(NOW - 30)
        await asyncio.wait_for(entered.wait(), 1)
        self.view["positions"].append(dict(id="35", instrumentId="7", side="SELL", quantity="1"))
        self.demo.account_changed()
        self.view["positions"].pop()
        self.runtime.book.terminal.add(("positions", "35"))
        self.demo.account_changed()
        self.signal(NOW)
        release.set()
        await asyncio.sleep(0)
        self.assertEqual([r["boundary_ms"] for r in self.sent], [NOW])

    async def test_expired_signal_is_consumed(self):
        await self.decide(NOW - 30001)
        self.assertFalse(self.sent)
        self.run_state.status.assert_called_with("Entry expired")

    async def test_external_exposure_leaves_too_little_margin(self):
        self.margin = "10.01"
        await self.decide()
        self.assertFalse(self.sent)
        self.run_state.status.assert_called_with("Insufficient free margin for this entry")

    async def test_expired_quote_for_an_unused_route_does_not_block_another_pair(self):
        self.estimate.mark("8", dict(b="1", a="2", t=str(NOW - MINUTE_MS)))
        self.runtime.current_view = lambda: {**self.view, **self.estimate.current()}
        await self.decide()
        self.assertEqual([order["instrument_id"] for order in self.sent], ["7"])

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


class DemoExecutionTests(unittest.TestCase):
    def test_fill_day_and_schedule_survive_a_gap_over_midnight(self):
        settings = dict(
            sizing=dict(mode="units", value="0.05"),
            allowed_directions="long_and_short",
            max_entries_per_day=2,
            daily_schedule=dict(
                entry_start_minute_utc=0, last_entry_minute_utc=720, exit_minute_utc=725
            ),
        )
        bot = dict(
            instrument_id="7",
            configuration=dict(execution=settings),
            history=[
                dict(
                    trades=[
                        dict(
                            boundary_ms=DAY_MS - MINUTE_MS,
                            fills=[
                                dict(deal_id="1", time=DAY_MS - 1),
                                dict(deal_id="2", time=DAY_MS),
                                dict(deal_id="2", time=DAY_MS),
                            ],
                        ),
                        dict(fills=[dict(deal_id="3", time=DAY_MS + 1)]),
                    ]
                )
            ],
        )
        demo = DemoExecution(Mock(), bot, "42", Mock())
        self.assertEqual(demo.entry_restriction(5 * MINUTE_MS), "")
        self.assertEqual(demo.entry_restriction(720 * MINUTE_MS), "Outside the UTC entry window")
        self.assertEqual(demo.entry_restriction(DAY_MS), "Entry expired at the UTC day boundary")
        self.assertEqual(
            demo.entry_restriction(DAY_MS + 5 * MINUTE_MS), "Daily entry limit reached"
        )
        after_gap = 2 * DAY_MS + 5 * MINUTE_MS
        self.assertEqual(demo.entry_restriction(after_gap), "")

        demo.runtime = Mock(manual_closes={})
        demo.runtime.current_view.return_value = dict(
            positions=[dict(id="35", side="BUY", instrumentId="7", quantity="1")]
        )
        demo.owned.add("35")
        demo.entries["35"] = dict(filled_at=DAY_MS + 1, side="BUY", fills=[dict(quantity="1")])
        demo.decide(TargetDecision(after_gap, StrategySignal.HOLD, None))
        self.assertEqual(demo.signal, TargetDecision(after_gap, StrategySignal.FLAT, 0))
