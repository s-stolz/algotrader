"""Translate completed strategy signals into account-bound market orders."""

import asyncio
import logging
import time
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

from domain.enums import StrategySignal
from domain.schedule import DAY_MS, DailyTradingSchedule
from fastapi import HTTPException

from live_trading.execution.entry_protection import EXITS, entry_distances, protection_warning
from live_trading.execution.entry_sizing import require_margin, size_entry
from live_trading.execution.netting import WAITING, Netting
from live_trading.recovery.command_recovery import (
    ReadbackTimer,
    conflicts_with_outcome,
    position_agrees,
    reconcile_command,
    reconcile_fill_history,
    unresolved,
)

logger = logging.getLogger(__name__)


ENTRY_WINDOW_MS = 30_000
# No account and instrument have demonstrated ownership and protection continuity yet.
VERIFIED_ROUTES: frozenset[tuple[str, str, str, str]] = frozenset()
VERIFIED_NETTED: frozenset[tuple[str, str]] = frozenset()
NETTED_UNAVAILABLE = (
    "Netted orders are unavailable until ownership and protection continuity are verified."
)


def require_current_entry(boundary):
    if not 0 <= time.time_ns() // 1_000_000 - boundary <= ENTRY_WINDOW_MS:
        raise ValueError("Entry expired")


class CloseDeferred(HTTPException):
    """The broker refused a close before dispatch. The original intent is still safe."""


def target_side(decision):
    target = decision.target_quantity
    return "BUY" if target > 0 else "SELL" if target < 0 else None


def supported(bot):
    config = bot["configuration"]
    settings = config["execution"]
    size = settings.get("sizing", {})
    route = (
        bot.get("environment"),
        bot.get("account_id"),
        bot.get("instrument_id"),
        config["symbol"],
    )
    default_market = (
        route[0] == "demo" and config["symbol"] == "BTCUSD" and config["timeframe"] == "M5"
    )
    return (
        (default_market or route in VERIFIED_ROUTES)
        and (
            (
                config.get("execution_mode", "targets") == "targets"
                and (
                    size.get("mode") in ("strategy", "units", "exposure", "equity_exposure")
                    or (
                        size.get("mode") in ("risk", "equity_risk")
                        and settings["stop_loss"]["mode"] != "none"
                    )
                )
            )
            or (
                config.get("execution_mode") == "orders"
                and size.get("mode") == "units"
                and Decimal(size["leverage"]) == 1
                and all(
                    settings[k]["mode"] in ("strategy", "none")
                    for k in ("stop_loss", "take_profit")
                )
            )
        )
        and all(
            settings[k]["mode"] in ("strategy", "none", "distance", "ticks")
            for k in ("stop_loss", "take_profit")
        )
    )


def netted_verified(account, instrument):
    return (account, instrument) in VERIFIED_NETTED


async def prepare_demo(enabled, directory, bot, view, account, opening_deals):
    if not enabled:
        return None
    if (bot.get("environment", view["environment"]), bot.get("account_id", view["accountId"])) != (
        view["environment"],
        view["accountId"],
    ):
        raise HTTPException(403, "Trading Account unavailable")
    bot = dict(bot, environment=view["environment"], account_id=view["accountId"])
    netted = view["mode"] == "NETTED"
    if netted and not netted_verified(view["accountId"], bot["instrument_id"]):
        raise HTTPException(409, NETTED_UNAVAILABLE)
    if view["mode"] not in ("HEDGED", "NETTED") or not supported(bot):
        raise HTTPException(409, "Choose a supported trading account and instrument")
    from live_trading.execution.resting_execution import RestingExecution

    adapter = (
        RestingExecution
        if bot["configuration"].get("execution_mode") == "orders"
        else DemoExecution
    )
    demo = adapter(directory, bot, view["accountId"], account, opening_deals)
    if netted:
        demo.netting = Netting(bot["instrument_id"], view)
    await demo.verify()
    return demo


class DemoExecution:
    def __init__(self, directory, bot, account_id, recover, opening_deals=None):
        self.recover = recover
        self.directory = directory
        self.account = account_id
        self.instrument = bot["instrument_id"]
        self.environment = bot.get("environment", "demo")
        self.symbol = bot["configuration"].get("symbol", "BTCUSD")
        self.settings = bot["configuration"]["execution"]
        self.schedule = DailyTradingSchedule.from_payload(self.settings.get("daily_schedule"))
        self.limit = self.settings.get("max_entries_per_day")
        # Stopped executions can still confirm late fills after this Bot restarts.
        self.opening_deals = opening_deals if opening_deals is not None else {}
        for run in bot.get("history", []) if self.limit else ():
            for trade in run.get("trades", []):
                if not trade.get("close_id"):
                    for fill in trade["fills"]:
                        self.count_opening_fill(fill)
        self.blocked = ""
        self.protection = None
        self.entries = {}
        self.amended_protections = {}
        self.awaiting_positions = {}
        self.orders = {}
        self.unsaved = {}
        self.owned = set()
        self.seen = set()
        self.awaiting_fill_history = set()
        self.wake = asyncio.Event()
        self.signal = None
        self.task = None
        self.rebuilding = False
        self.reductions = {}
        self.exit_check_boundary = None
        self.reserved_close = None
        self.epoch = 0
        self.netting: Netting | None = None

    def command(self, boundary, side, row=None):
        return dict(
            account_id=self.account,
            instrument_id=self.instrument,
            command_id=str(uuid4()),
            boundary_ms=boundary,
            side=side,
            quantity=row["quantity"] if row else "0",
            close_id=row["id"] if row else None,
        )

    async def broker(self, command, check=False):
        return await self.directory.request(
            "POST",
            self.directory.broker_url + f"/accounts/{self.environment}-orders",
            params={"check": "true"} if check else {},
            headers={"X-Account-Id": self.account},
            json=dict(
                command, environment=self.environment, symbol=self.symbol, netted=bool(self.netting)
            ),
        )

    async def verify(self):
        command = self.command(time.time_ns() // 1_000_000, "BUY")
        self.market = await self.broker(dict(command, sizing_check="market"), check=True)

    def start(self, execution):
        self.execution = execution
        self.runtime = execution.runtime
        self.url = execution.url + "/commands"
        self.runtime.listeners.add(self.account_changed)
        if self.netting:
            self.runtime.netting_listeners.add(self.observe_netting)
        self.observe_netting()
        self.task = asyncio.create_task(self.run())
        self.runtime.demo_tasks[self.task] = self.wake
        self.task.add_done_callback(self.runtime.demo_tasks.pop)

    def interrupt(self):
        self.epoch += 1
        if self.signal:
            self.recover_targets(self.signal.boundary_ms, [self.signal])
            self.signal = None

    def recover_targets(self, boundary, decisions):
        if self.netting and not self.netting.accepts_decision(boundary):
            return
        # The feed omits HOLDs and broker evidence can arrive after candle recovery.
        if self.schedule:
            self.exit_check_boundary = boundary
        for decision in decisions:
            if self.netting and not self.netting.accepts_decision(decision.boundary_ms):
                continue
            self.signal = None
            for side, exposure in (("BUY", 1), ("SELL", -1)):
                if StrategySignal.applies(decision.signal, exposure):
                    self.reductions[side] = (boundary, target_side(decision))
        self.wake.set()

    def netting_inputs(self):
        return self.orders.values(), (), self.pending() or self.reserved_close is not None

    def handoff(self):
        self.owned.clear()
        self.awaiting_positions.clear()

    def observe_netting(self, book=None):
        netting = self.netting
        if not netting:
            return
        if book or self.runtime.current_view():
            previous = netting.reason
            netting.reason, handoff = netting.observe(
                book or self.runtime.book, *self.netting_inputs()
            )
            if handoff:
                self.handoff()
            if not netting.reason and (previous or handoff):
                # Candle evaluation may finish after the account has cleared.
                netting.eligible_from_ms = max(
                    netting.eligible_from_ms, time.time_ns() // 1_000_000, netting.last_fill + 1
                )
            if previous != netting.reason:
                self.execution.status(netting.reason)
            if not handoff and (not netting.reason or self.awaiting_reversal(netting.reason)):
                return
        self.discard_decisions()

    def awaiting_reversal(self, reason):
        return (
            reason == WAITING
            and self.signal
            and any(
                order.get("close_id")
                and order["boundary_ms"] == self.signal.boundary_ms
                and unresolved(order)
                for order in self.orders.values()
            )
        )

    def discard_decisions(self):
        self.signal = None
        self.exit_check_boundary = None
        self.epoch += 1
        self.reductions.clear()

    def mode_allowed(self, view):
        if self.netting:
            return view["mode"] == "NETTED" and netted_verified(self.account, self.instrument)
        return view["mode"] == "HEDGED"

    def account_changed(self):
        self.observe_netting()
        if not self.runtime.current_view():
            self.interrupt()
        if self.owned.intersection(self.runtime.manual_closes):
            self.signal = None
        self.wake.set()

    def exit_due(self, boundary):
        return self.schedule and any(
            boundary >= self.schedule.exit_timestamp(self.entries[row["id"]]["filled_at"])
            for row in self.positions()
        )

    def count_opening_fill(self, fill):
        day = fill["time"] // DAY_MS
        self.opening_deals.setdefault(day, set()).add(fill["deal_id"])

    def daily_limit_reached(self, boundary):
        return self.limit and len(self.opening_deals.get(boundary // DAY_MS, ())) >= self.limit

    def entry_restriction(self, boundary):
        if self.schedule:
            if boundary % DAY_MS == 0:
                return "Entry expired at the UTC day boundary"
            if not self.schedule.allows_entry(boundary):
                return "Outside the UTC entry window"
        if self.daily_limit_reached(boundary):
            return "Daily entry limit reached"
        return ""

    def hold_until_reconciled(self, boundary):
        if self.schedule and (self.awaiting_positions or self.pending()):
            self.recover_targets(boundary, [])

    def decide(self, decision):
        if self.netting and not self.netting.accepts_decision(decision.boundary_ms):
            return
        self.decide_market_order(decision)

    def decide_market_order(self, decision):
        boundary = decision.boundary_ms
        due = self.exit_due(boundary)
        disabled = getattr(decision, "blocked_entry", None)
        if due:
            decision = replace(decision, signal=StrategySignal.FLAT, target_quantity=0)
        elif decision.target_quantity is None and not disabled:
            self.hold_until_reconciled(boundary)
            return
        if self.awaiting_positions:
            self.recover_targets(boundary, [decision])
            return
        if self.owned.intersection(self.runtime.manual_closes):
            return
        if self.management_issue():
            self.recover_targets(boundary, [decision])
            return
        if self.pending() or self.signal or self.rebuilding or self.reductions:
            self.recover_targets(boundary, [decision])
            self.execution.status("Waiting for broker confirmation")
            return
        target = self.permitted_target(boundary, decision.target_quantity, decision, due, disabled)
        if target is None:
            return
        if not target and decision.target_quantity:
            decision = replace(decision, signal=StrategySignal.FLAT, target_quantity=0)
        try:
            self.sizing_inputs = (
                self.capture_valuation() if target and not self.positions() else None
            )
        except ValueError as exc:
            self.execution.status(str(exc))
            return
        self.target = target
        self.protection = decision.protection
        self.signal = decision
        self.wake.set()

    def permitted_target(self, boundary, target, decision, due, disabled):
        rows = self.positions()
        exposure = (1 if rows[0]["side"] == "BUY" else -1) if rows else 0
        if disabled:
            self.blocked = f"{disabled.name.capitalize()} entries disabled"
            self.execution.status(self.blocked)
        if not due and decision and not StrategySignal.applies(decision.signal, exposure):
            return None
        if not disabled:
            self.blocked = self.entry_restriction(boundary) if target else ""
            if self.blocked:
                self.execution.status(self.blocked)
        if due:
            return 0
        if self.blocked and target:
            return 0 if target * exposure < 0 else None
        return target

    def pending(self):
        return bool(self.unsaved) or any(unresolved(order) for order in self.orders.values())

    def positions(self):
        view = self.runtime.current_view()
        if self.netting and self.netting.manual:
            return []
        return [r for r in view["positions"] if r["id"] in self.owned] if view else []

    def management_issue(self):
        view = self.runtime.current_view()
        if view and self.seen:
            reconcile_fill_history(self.orders.values(), view, self.awaiting_fill_history)
        if self.awaiting_fill_history or (
            view and any(conflicts_with_outcome(order, view) for order in self.orders.values())
        ):
            return "Waiting for consistent broker fills"
        rows = self.positions()
        for row in rows:
            command = self.entries.get(row["id"])
            if not command:
                continue
            filled = sum(Decimal(fill["quantity"]) for fill in command["fills"])
            if not position_agrees(command, self.instrument, rows, row["id"], filled):
                return "Waiting for a matching broker position"
            amended = self.amended_protections.get(row["id"], {})
            if warning := protection_warning(row, command, amended):
                return warning
            for _, field, price, _, _ in EXITS:
                if field not in command and price not in amended and row.get(price) is not None:
                    return "Check broker protection on the managed position"
        return ""

    def eligible(self):
        view = self.runtime.current_view()
        return (
            not self.rebuilding
            and not self.execution.stopped
            and not self.runtime.closing
            and view
            and view["permission"] == "Trading"
            and self.mode_allowed(view)
            and not (self.netting and self.netting.reason)
            and not self.awaiting_positions
            and not self.management_issue()
            and not self.owned.intersection(self.runtime.manual_closes)
        )

    def needs_readback(self):
        return self.pending()

    async def ensure_account_view(self, refresh: bool) -> bool:
        if refresh:
            await self.recover(self.environment, self.account, refresh=True)
        if not self.runtime.book:
            await self.recover(self.environment, self.account)
        # A loading book wakes us on delivery or invalidation. Another immediate
        # readback would supersede the account refresh that installed it.
        return self.runtime.current_view() is not None

    async def run(self):
        timer = ReadbackTimer()
        try:
            while not self.execution.stopped or self.pending() or self.reserved_close:
                try:
                    refresh = (
                        self.needs_readback() or self.awaiting_positions or self.management_issue()
                    )
                    due = await timer.due(self.wake, bool(refresh or self.reserved_close))
                    await self.save_outcomes()
                    if self.reserved_close and (self.execution.stopped or self.runtime.closing):
                        command, row = self.reserved_close
                        self.reserved_close = None
                        await self.dispatch(command, False, recovered=True, row=row)
                    if self.runtime.closing:
                        if self.execution.stopped:
                            await self.reconcile()
                        return
                    if not await self.ensure_account_view(bool(due and refresh)):
                        continue
                    await self.reconcile()
                    self.observe_netting()
                    await self.process_ready()
                except Exception:
                    logger.warning("Checking Bot command outcome", exc_info=True)
                    self.execution.status("Checking broker outcome")
                    await asyncio.sleep(2)
                    self.wake.set()
            for command in self.orders.values():
                self.runtime.stopped_commands.observe(
                    self.directory, self.url, self.execution.bot_id, self.instrument, command
                )
        finally:
            self.runtime.listeners.discard(self.account_changed)
            if self.netting:
                self.runtime.netting_listeners.discard(self.observe_netting)

    def check_recovered_exit(self):
        boundary = self.exit_check_boundary
        if boundary is None or self.pending() or not self.eligible():
            return
        self.exit_check_boundary = None
        if self.exit_due(boundary):
            self.signal = None
            self.reductions.update(BUY=(boundary, None), SELL=(boundary, None))

    async def process_ready(self):
        self.check_recovered_exit()
        if self.reserved_close:
            await self.check_reserved_close(*self.reserved_close)
        elif self.eligible() and not self.pending():
            if self.reductions:
                positions = self.positions()
                side = positions[0]["side"] if positions else None
                reduction = self.reductions.get(side)
                if reduction and reduction[1] != side:
                    await self.advance(reduction[0], None, recovered=True)
                else:
                    self.reductions.clear()
            elif self.signal:
                await self.advance(self.signal.boundary_ms, target_side(self.signal))

    def remaining_position(self, row):
        for position in self.positions():
            if (
                position["id"] == row["id"]
                and position["side"] == row["side"]
                and position["instrumentId"] == row["instrumentId"]
            ):
                return position
        return None

    async def check_reserved_close(self, command, row):
        eligible = self.eligible()
        if not eligible and not (
            self.execution.stopped
            or row["id"] in self.runtime.manual_closes
            or (self.netting and self.netting.manual)
        ):
            return
        reduction = self.reductions.get(row["side"])
        current = self.remaining_position(row)
        required = eligible and reduction is not None and reduction[1] != row["side"]
        ready = False
        if required and current:
            remaining = Decimal(current["quantity"])
            reserved = Decimal(command.get("position_quantity", command["quantity"]))
            retry_resize = Decimal(row["quantity"]) < reserved
            if retry_resize or 0 < remaining < reserved:
                await self.resize_close(command, row if retry_resize else current)
                return
            ready = remaining == reserved
        self.reserved_close = None
        self.reductions.clear()
        await self.dispatch(command, ready, recovered=True, row=row)

    async def resize_close(self, command, position):
        # Only the single writer holding this never-dispatched reservation can
        # resize it. Replay the same write on a lost response before rechecking.
        self.reserved_close = command, position
        resized = dict(command, quantity=position["quantity"])
        if "position_quantity" in command:
            resized["position_quantity"] = position["quantity"]
            resized["quantity"] = min(command["quantity"], position["quantity"], key=Decimal)
        intent = self.intent(resized)
        intent["reserved_quantity"] = command["quantity"]
        await self.directory.request("POST", self.url, json=intent)
        self.reserved_close = resized, position
        self.wake.set()

    async def advance(self, boundary, side, recovered=False):
        positions = self.positions()
        if any(
            order["close_id"] == row["id"] and order["status"] == "filled"
            for row in positions
            for order in self.orders.values()
        ):
            return
        if positions and positions[0]["side"] == side:
            self.signal = None
            return
        row = positions[0] if positions else None
        if not row and not side:
            self.signal = None
            self.check_readback()
            return
        command = self.command(
            boundary, side or ("BUY" if row and row["side"] == "SELL" else "SELL"), row
        )
        valuation = None
        required = Decimal(0)
        if not row:
            decision = self.signal
            try:
                valuation, required = await self.prepare_entry(command)
                if self.signal is not decision:
                    return
            except ArithmeticError:
                self.execution.status("Check entry size and protection against broker precision")
                return
            except (ValueError, HTTPException) as exc:
                self.execution.status(
                    str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                )
                return
            finally:
                if self.signal is decision:
                    self.signal = None
        self.execution.status("Checking broker outcome")
        try:
            await self.submit(command, row, recovered, valuation, required)
        except Exception:
            self.signal = None
            raise

    def capture_valuation(self):
        view = self.runtime.current_view()
        require_margin(view, Decimal(0))
        estimate = self.runtime.book.estimate
        if estimate:
            conversion = estimate.entry_conversion(self.instrument)
        elif (self.environment, self.symbol, view["currency"]) == ("demo", "BTCUSD", "USD"):
            conversion = Decimal(1)
        else:
            raise ValueError("Entry expired. Currency conversion unavailable")
        return self.runtime.generation, dict(view), conversion

    async def prepare_entry(self, command, *, committed=Decimal(0), allowed=None):
        require_current_entry(command["boundary_ms"])
        generation, view, conversion = self.sizing_inputs or self.capture_valuation()
        valuation = dict(
            equity=view["equity"], currency=view["currency"], valuation_ms=view["time"]
        )
        self.market = await self.broker(dict(command, sizing_check="market"), check=True)
        self.market["conversion"] = conversion
        command.update(entry_distances(self.settings, self.protection, self.market))
        quantity, required = size_entry(
            self.settings,
            self.target,
            command["side"],
            self.market,
            view,
            command.get("stop_distance"),
            committed=committed,
        )
        command["quantity"] = quantity
        check = await self.broker(dict(command, sizing_check="margin"), check=True)
        required = max(required, Decimal(check["margin"]))
        current = allowed() if allowed else self.signal
        if not current or generation != self.runtime.generation or not self.eligible():
            raise ValueError("Account or management changed")
        require_margin(view, required)
        require_margin(self.runtime.current_view(), required)
        return valuation, required

    def intent(self, command, valuation=None):
        intent = {k: v for k, v in command.items() if k not in ("account_id", "instrument_id")}
        if valuation:
            intent.update(valuation)
        intent["execution_id"] = self.execution.run["execution_id"]
        return intent

    async def submit(self, command, row, recovered, valuation, required, *, allowed=None):
        epoch = self.epoch
        identity = command["command_id"]
        intent = self.intent(command, valuation)
        generation = self.runtime.generation
        while True:
            try:
                await self.directory.request("POST", self.url, json=intent)
                break
            except HTTPException as exc:
                if exc.status_code == 409:
                    self.reductions.clear()
                if exc.status_code == 503 and row and not self.execution.stopped:
                    # Only this writer knows the broker call has not started.
                    # Expire the reversal and replay the identical reservation.
                    self.interrupt()
                    recovered = True
                    self.execution.status("Waiting to save close")
                    await asyncio.sleep(2)
                    if not self.execution.stopped:
                        continue
                if exc.status_code != 503 and not self.execution.stopped:
                    raise
                self.unsaved[identity] = dict(status="rejected", reason="Intent not acknowledged")
                self.wake.set()
                return
        current = (
            epoch == self.epoch
            and generation == self.runtime.generation
            and (not row or row in self.positions())
            and (allowed is None or allowed())
        )
        if row and (recovered or self.reductions or not current):
            # A refresh can replace the snapshot without a feed interruption.
            # Expire the reversal entry and recheck the unsent close against the latest target.
            if not current or "position_quantity" not in command:
                self.interrupt()
            self.reserved_close = command, row
            if current and "position_quantity" in command:
                await self.check_reserved_close(command, row)
            self.wake.set()
            return
        await self.dispatch(command, current, recovered=False, row=row, required=required)

    def dispatch_restriction(self, command, current, row):
        if not current and command.get("oco_group"):
            return dict(status="cancelled", reason="OCO entry no longer eligible before dispatch")
        if not row and (reason := self.entry_restriction(command["boundary_ms"])):
            return dict(status="rejected", reason=reason)
        if not current or not self.eligible():
            return dict(status="rejected", reason="Account or management changed")
        return None

    async def dispatch(self, command, current, recovered, row, required=None):
        identity = command["command_id"]
        order = self.orders[identity] = dict(command, status="submitting")
        result = self.dispatch_restriction(command, current, row)
        if result is None:
            try:
                if not row:
                    require_margin(self.runtime.current_view(), required)
                    require_current_entry(command["boundary_ms"])
                # Keep the recovered candle boundary on the intent. The broker
                # checks the age of this new close against the current quote.
                if recovered:
                    request = dict(command, boundary_ms=time.time_ns() // 1_000_000)
                else:
                    request = command
                result = await self.broker({k: v for k, v in request.items() if k != "oco_group"})
            except CloseDeferred as exc:
                del self.orders[identity]
                self.signal = None
                # A decision received during the request supersedes this reduction.
                self.reductions.setdefault(row["side"], (command["boundary_ms"], None))
                self.reserved_close = command, row
                self.execution.status(str(exc.detail))
                return
            except ValueError as exc:
                result = dict(status="rejected", reason=str(exc))
            except HTTPException as exc:
                result = dict(
                    status="rejected" if exc.status_code == 409 else "unknown",
                    reason=str(exc.detail),
                )
        order.update(result)
        if result["status"] == "rejected":
            # Entry decisions are consumed before reservation. Only a close can
            # still own a queued reversal when its reservation returns.
            if row:
                self.signal = None
            self.execution.status(result.get("reason", "Broker rejected order"))
        self.unsaved[identity] = result
        await self.save_outcomes()
        self.wake.set()

    async def save_outcomes(self):
        for identity, result in list(self.unsaved.items()):
            try:
                await self.directory.request("PATCH", self.url + "/" + identity, json=result)
            except HTTPException as exc:
                if exc.status_code != 404 or identity in self.orders:
                    raise
            del self.unsaved[identity]
            self.execution.notify()

    async def reconcile(self):
        view = self.runtime.current_view()
        if not view:
            return
        for command in self.orders.values():
            if command["status"] == "filled":
                continue
            if "pending_deal" in command:
                self.awaiting_fill_history.add(command["pending_deal"]["id"])
            if await reconcile_command(
                self.directory,
                self.url,
                self.instrument,
                command,
                view,
                self.seen,
                self.record_entry,
            ):
                if command["status"] == "rejected":
                    self.signal = None
                    self.execution.status("Order ended without a fill")
                elif command["status"] == "partially filled":
                    self.signal = None
                self.execution.notify()
        if self.rebuilding:
            return
        self.check_readback()

    def record_entry(self, command, deal):
        if self.limit:
            self.count_opening_fill(command["fills"][-1])
        command.setdefault("filled_at", deal["time"])
        if self.execution.stopped or (self.netting and self.netting.manual):
            return
        identity = deal["positionId"]
        self.owned.add(identity)
        self.entries[identity] = command
        self.awaiting_positions[identity] = deal["time"]

    def check_readback(self):
        rows = self.positions()
        for row in rows:
            self.awaiting_positions.pop(row["id"], None)
        for identity, filled_at in list(self.awaiting_positions.items()):
            if ("positions", identity) in self.runtime.evidence.terminal or (
                self.runtime.book and self.runtime.book.snapshot_time > filled_at
            ):
                del self.awaiting_positions[identity]
        if self.awaiting_positions:
            protected = any(
                "stop_distance" in self.entries[key] or "target_distance" in self.entries[key]
                for key in self.awaiting_positions
            )
            prefix = "Protection unconfirmed. " if protected else ""
            self.execution.status(prefix + "Waiting for broker position")
            return
        if warning := self.management_issue():
            self.interrupt()
            self.execution.status(warning)
            return
        if not self.pending() and not self.signal and self.orders:
            if list(self.orders.values())[-1]["status"] in ("filled", "partially filled"):
                self.execution.status(self.blocked)
