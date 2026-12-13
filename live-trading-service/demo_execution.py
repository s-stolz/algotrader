"""Translate completed strategy signals into hedged demo market orders."""

import asyncio
import logging
import time
from decimal import Decimal
from uuid import uuid4

from command_recovery import (
    ReadbackTimer,
    conflicts_with_outcome,
    position_agrees,
    reconcile_command,
    reconcile_fill_history,
    unresolved,
)
from domain.enums import StrategySignal
from entry_protection import EXITS, entry_distances, protection_warning
from entry_sizing import require_margin, size_entry
from fastapi import HTTPException

logger = logging.getLogger(__name__)


ENTRY_WINDOW_MS = 30_000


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
    return (
        bot.get("environment") == "demo"
        and config["symbol"] == "BTCUSD"
        and config["timeframe"] == "M5"
        and (
            (config.get("execution_mode") == "targets" and size.get("mode") == "strategy")
            or (
                (config["strategy_id"], config["strategy_version"])
                in (("sma_crossover", 2), ("rsi_momentum", 1))
                and (
                    size.get("mode") in ("units", "exposure", "equity_exposure")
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
                and config["strategy_id"] != "opening_range_breakout"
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
        and not any(
            settings.get(k)
            for k in ("daily_schedule", "max_entries_per_day", "max_position_quantity")
        )
    )


async def prepare_demo(enabled, directory, bot, view, account):
    if not enabled:
        return None
    if view["mode"] != "HEDGED" or not supported(dict(bot, environment=view["environment"])):
        raise HTTPException(409, "Choose a supported hedged demo setup")
    from resting_execution import RestingExecution

    adapter = (
        RestingExecution
        if bot["configuration"].get("execution_mode") == "orders"
        else DemoExecution
    )
    demo = adapter(directory, bot, view["accountId"], account)
    await demo.verify()
    return demo


class DemoExecution:
    def __init__(self, directory, bot, account_id, recover):
        self.recover = recover
        self.directory = directory
        self.account = account_id
        self.instrument = bot["instrument_id"]
        self.settings = bot["configuration"]["execution"]
        self.protection = None
        self.entries = {}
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
        self.reserved_close = None
        self.epoch = 0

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
            self.directory.broker_url + "/accounts/demo-orders",
            params={"check": "true"} if check else {},
            headers={"X-Account-Id": self.account},
            json=command,
        )

    async def verify(self):
        command = self.command(time.time_ns() // 1_000_000, "BUY")
        self.market = await self.broker(dict(command, sizing_check="market"), check=True)

    def start(self, execution):
        self.execution = execution
        self.runtime = execution.runtime
        self.url = execution.url + "/commands"
        self.runtime.listeners.add(self.account_changed)
        self.task = asyncio.create_task(self.run())
        self.runtime.demo_tasks[self.task] = self.wake
        self.task.add_done_callback(self.runtime.demo_tasks.pop)

    def interrupt(self):
        self.epoch += 1
        if self.signal:
            self.recover_targets(self.signal.boundary_ms, [self.signal])
            self.signal = None

    def recover_targets(self, boundary, decisions):
        # Exposure may still be unknown. Keep the latest applicable target for each side.
        for decision in decisions:
            self.signal = None
            for side, exposure in (("BUY", 1), ("SELL", -1)):
                if StrategySignal.applies(decision.signal, exposure):
                    self.reductions[side] = (boundary, target_side(decision))
        self.wake.set()

    def account_changed(self):
        if not self.runtime.current_view():
            self.interrupt()
        if self.owned.intersection(self.runtime.manual_closes):
            self.signal = None
        self.wake.set()

    def decide(self, decision):
        boundary = decision.boundary_ms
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
        rows = self.positions()
        exposure = (1 if rows[0]["side"] == "BUY" else -1) if rows else 0
        if not StrategySignal.applies(decision.signal, exposure):
            return
        target = decision.target_quantity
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

    def pending(self):
        return bool(self.unsaved) or any(unresolved(order) for order in self.orders.values())

    def positions(self):
        view = self.runtime.current_view()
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
            command = self.entries[row["id"]]
            filled = sum(Decimal(fill["quantity"]) for fill in command["fills"])
            if not position_agrees(command, self.instrument, rows, row["id"], filled):
                return "Waiting for a matching broker position"
            if warning := protection_warning(row, command):
                return warning
            for _, field, price, _, _ in EXITS:
                if field not in command and row.get(price) is not None:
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
            and view["mode"] == "HEDGED"
            and not self.awaiting_positions
            and not self.management_issue()
            and not self.owned.intersection(self.runtime.manual_closes)
        )

    def needs_readback(self):
        return self.pending()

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
                    if due and refresh:
                        await self.recover("demo", self.account, refresh=True)
                    if not self.runtime.current_view():
                        await self.recover("demo", self.account)
                    await self.reconcile()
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

    async def process_ready(self):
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
        if not eligible and not (self.execution.stopped or row["id"] in self.runtime.manual_closes):
            return
        reduction = self.reductions.get(row["side"])
        current = self.remaining_position(row)
        required = eligible and reduction is not None and reduction[1] != row["side"]
        ready = False
        if required and current:
            remaining = Decimal(current["quantity"])
            reserved = Decimal(command["quantity"])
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
            return
        command = self.command(
            boundary, side or ("BUY" if row and row["side"] == "SELL" else "SELL"), row
        )
        valuation = None
        required = Decimal(0)
        if not row:
            try:
                valuation, required = await self.prepare_entry(command)
            except ArithmeticError:
                self.execution.status("Check entry size and protection against broker precision")
                return
            except (ValueError, HTTPException) as exc:
                self.execution.status(
                    str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                )
                return
            finally:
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
        conversion = Decimal(1)
        if view["currency"] != "USD":
            estimate = self.runtime.book.estimate
            if not estimate:
                raise ValueError("Entry expired. Currency conversion unavailable")
            conversion = estimate.entry_conversion(self.instrument)
        return self.runtime.generation, dict(view), conversion

    async def prepare_entry(self, command):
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
        )
        command["quantity"] = quantity
        check = await self.broker(dict(command, sizing_check="margin"), check=True)
        required = max(required, Decimal(check["margin"]))
        if not self.signal or generation != self.runtime.generation or not self.eligible():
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

    async def submit(self, command, row, recovered, valuation, required):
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
        )
        if row and (recovered or self.reductions or not current):
            # A refresh can replace the snapshot without a feed interruption.
            # Expire the reversal entry and recheck the unsent close against the latest target.
            self.interrupt()
            self.reserved_close = command, row
            self.wake.set()
            return
        await self.dispatch(command, current, recovered=False, row=row, required=required)

    async def dispatch(self, command, current, recovered, row, required=None):
        identity = command["command_id"]
        order = self.orders[identity] = dict(command, status="pending")
        if not current or not self.eligible():
            result = dict(status="rejected", reason="Account or management changed")
        else:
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
                result = await self.broker(request)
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
        if self.execution.stopped:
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
                self.execution.status("")
