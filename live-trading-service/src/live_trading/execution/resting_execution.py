"""Manage resting entries from confirmed broker rows and account-scoped deals."""

import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal

from domain.orders import OrderAction, OrderCommand
from domain.schedule import DAY_MS, MINUTE_MS
from fastapi import HTTPException

from live_trading.execution.demo_execution import DemoExecution, require_current_entry
from live_trading.execution.entry_protection import TIERS_UNAVAILABLE
from live_trading.execution.entry_sizing import require_margin, size_entry
from live_trading.recovery.command_recovery import command_evidence, position_agrees, unresolved

TERMINAL = {"cancelled", "expired", "filled", "rejected"}


def price(value):
    return format(Decimal(str(value)), "f")


def requires_tiers(protection):
    tiers = protection.take_profits if protection else ()
    return len(tiers) > 1 or (len(tiers) == 1 and tiers[0].fraction != 1)


def levels(protection, settings):
    if not protection:
        return {}
    if any(
        (
            protection.stop_loss_pct,
            protection.take_profit_pct,
            protection.stop_loss_distance,
            protection.take_profit_distance,
        )
    ):
        raise ValueError("This demo entry requires absolute protection prices")
    result = {}
    if protection.stop_price and settings["stop_loss"]["mode"] == "strategy":
        result["stop"] = price(protection.stop_price)
    if protection.take_profits and settings["take_profit"]["mode"] == "strategy":
        if requires_tiers(protection):
            raise ValueError(TIERS_UNAVAILABLE)
        result["profit"] = price(protection.take_profits[0].price)
    return result


@dataclass
class Protection:
    position: str
    side: str
    fields: dict
    order_id: str | None = None
    observed: bool = False

    def matches(self, row, instrument):
        return (
            row["id"] == self.position
            and row["instrumentId"] == instrument
            and row["side"] == self.side
            and all(
                row.get(field) is not None and Decimal(row[field]) == Decimal(self.fields[key])
                for key, field in (("stop", "stopLoss"), ("profit", "takeProfit"))
                if key in self.fields
            )
        )


@dataclass
class Replacement:
    command: OrderCommand
    signal: int
    members: tuple["Entry", ...]


@dataclass
class Entry:
    key: str
    signal: int
    side: str
    instruction: dict
    quantity: str = ""
    executed: Decimal = Decimal(0)
    group: str | None = None
    oco_group: str | None = None
    flat_only: bool = False
    exit_at: int | None = None
    exit_open: int | None = None
    cancel_at: int | None = None
    last_cancel: int | None = None
    identity: str = ""
    outcome: dict = field(default_factory=lambda: dict(status="pending", fills=[]))
    saved: dict = field(default_factory=dict)
    replacement: Replacement | None = None
    cancellation: str | None = None
    reserved_cancel: dict | None = None
    amendment: tuple[str, dict, OrderCommand] | None = None

    @property
    def active(self):
        return self.outcome["status"] not in TERMINAL

    @property
    def broker_id(self):
        return self.outcome.get("order_id")

    @property
    def filled(self):
        return sum((Decimal(fill["quantity"]) for fill in self.outcome["fills"]), Decimal(0))

    @property
    def missing_fills(self):
        return self.filled < self.executed

    def track_execution(self, book):
        order_id = self.broker_id or book.order_clients.get(self.identity)
        if not order_id:
            return
        quantity = Decimal(self.quantity)
        self.executed = max(
            self.executed,
            book.executed_orders.get(order_id, Decimal(0)),
            quantity - book.order_remaining.get(order_id, quantity),
        )
        confirmed = book.executed_orders.get(order_id, Decimal(0))
        if self.oco_group and 0 < confirmed <= quantity:
            self.outcome["executed_quantity"] = price(confirmed)
        if book.order_outcomes.get(order_id) == "filled":
            self.executed = quantity

    def observation_view(self, book, instrument, order):
        view = book.view
        if not self.oco_group or not order:
            return view
        rows = [r for r in view["orders"] if r["id"] == order]
        if len(rows) != 1:
            return view
        row = rows[0]
        if (
            row["instrumentId"] != instrument
            or row["side"] != self.side
            or row.get("clientOrderId") not in (None, self.identity)
            or not row["time"]
        ):
            return view
        # A newer deal confirms execution before the order stream catches up.
        # Keep the original row for dispatch checks and readback.
        if any(
            d.get("orderId") == order and (d.get("time") or 0) > row["time"] for d in view["deals"]
        ):
            return dict(view, orders=[r for r in view["orders"] if r is not row])
        return view

    def consistent(self, book, instrument, *, observing=False):
        order = self.broker_id or book.order_clients.get(self.identity)
        if not order and not any(
            d.get("clientOrderId") == self.identity for d in book.view["deals"]
        ):
            return True
        command = dict(
            self.outcome,
            command_id=self.identity,
            resting=self.instruction,
            order_id=order,
            boundary_ms=self.signal,
            side=self.side,
            quantity=self.quantity,
            status="pending",
        )
        view = self.observation_view(book, instrument, order) if observing else book.view
        evidence = command_evidence(command, instrument, view)
        if not evidence:
            return False
        identity, _, _, total, _ = evidence
        active = [r for r in view["orders"] if r["id"] == identity]
        return not active or (
            len(active) == 1
            and 0 < Decimal(active[0]["quantity"]) <= Decimal(self.quantity) - total
            and identity not in book.order_outcomes
        )

    def observe(self, book, instrument):
        if not self.broker_id and self.identity in book.order_clients:
            self.outcome["order_id"] = book.order_clients[self.identity]
        fills = self.outcome["fills"]
        seen = {f["deal_id"] for f in fills}
        for deal in reversed(book.view["deals"]):
            if deal["id"] in seen or not self.matches(deal, instrument):
                continue
            self.outcome["order_id"] = deal["orderId"]
            fills.append(
                dict(
                    deal_id=deal["id"],
                    position_id=deal["positionId"],
                    order_id=deal["orderId"],
                    quantity=deal["quantity"],
                    price=deal["price"],
                    time=deal["time"],
                )
            )
        row = self.row(book)
        status = book.order_outcomes.get(self.broker_id)
        self.track_execution(book)
        if fills and self.filled >= Decimal(self.quantity):
            status = "filled"
        if status:
            self.outcome.update(status=status, remaining="0")
        elif self.active and (row or (self.oco_group and fills)):
            remaining = Decimal(self.quantity) - self.filled
            if row:
                remaining = min(Decimal(row["quantity"]), remaining)
            self.outcome.update(
                status="partial" if fills else "accepted", remaining=price(remaining)
            )
        return row

    def matches(self, deal, instrument):
        if not deal.get("orderId") or not deal.get("positionId"):
            return False
        if deal["instrumentId"] != instrument or deal["side"] != self.side:
            return False
        if self.broker_id:
            return self.broker_id == deal["orderId"]
        return self.identity == deal.get("clientOrderId")

    def row(self, book):
        return next((r for r in book.view["orders"] if r["id"] == self.broker_id), None)


class RestingExecution(DemoExecution):
    def __init__(self, directory, bot, account_id, recover, opening_deals=None):
        super().__init__(directory, bot, account_id, recover, opening_deals)
        self.settings = bot["configuration"]["execution"]
        self.resting_entries: list[Entry] = []
        self.market_exits = {}
        self.queue = deque()
        self.outstanding: dict[str, dict] = {}
        self.protections: dict[str, Protection] = {}
        self.cancellations: dict[str, dict] = {}
        self.consumed = set()
        self.boundary = 0
        self.latest_open = 0
        self.decision_epoch = 0

    async def verify(self):
        await super().verify()
        self.tick = float(self.market["tick_size"])

    def start(self, execution):
        super().start(execution)
        self.resting_url = execution.url + "/resting"
        if not execution.stopped:
            execution.feed.traded.on_open = self.observe_open

    def observe_open(self, instant):
        self.latest_open = max(self.latest_open, instant)
        if any(instant >= exit_at for exit_at in self.market_exits.values()):
            self.wake.set()
        for entry in self.resting_entries:
            if entry.exit_at is not None and instant >= entry.exit_at and entry.exit_open is None:
                entry.exit_open = instant
                self.wake.set()

    async def process_ready(self):
        if self.reserved_close:
            await self.check_reserved_close(*self.reserved_close)
            return
        if not self.eligible():
            return
        for row in self.positions():
            command = self.entries.get(row["id"])
            if not command:
                continue
            exit_at = self.market_exits.get(command["command_id"])
            if exit_at and self.latest_open >= exit_at and self.can_schedule_close(row):
                side = "SELL" if row["side"] == "BUY" else "BUY"
                self.reductions[row["side"]] = (self.latest_open, None)
                close = self.command(self.latest_open, side, row)
                await self.submit(close, row, True, None, Decimal(0))
                return
        for entry in self.resting_entries:
            if entry.exit_open is None:
                continue
            positions = {fill["position_id"] for fill in entry.outcome["fills"]}
            for row in self.positions():
                if row["id"] not in positions or not self.can_schedule_close(row):
                    continue
                side = "SELL" if row["side"] == "BUY" else "BUY"
                self.reductions[row["side"]] = (entry.exit_open, None)
                command = self.command(entry.exit_open, side, row)
                await self.submit(command, row, True, None, Decimal(0))
                return

    def can_schedule_close(self, row):
        return not any(
            order["close_id"] == row["id"]
            and ("position_quantity" not in order or unresolved(order))
            for order in self.orders.values()
        )

    def pending(self):
        return (
            super().pending()
            or bool(self.outstanding or self.protections or self.cancellations)
            or any(
                e.active or e.cancellation or e.missing_fills or e.filled < Decimal(e.quantity)
                for e in self.resting_entries
            )
        )

    def needs_readback(self):
        book = self.runtime.book
        if super().pending() or self.protections or not book:
            return True
        for entry in self.resting_entries:
            if entry.missing_fills or not entry.consistent(book, self.instrument):
                return True
            if not entry.active:
                continue
            if (
                entry.outcome["status"] in {"pending", "unknown"}
                or entry.amendment
                or entry.cancel_at is not None
                or entry.cancellation
                or entry.broker_id in self.runtime.manual_cancels
                or not entry.row(book)
            ):
                return True
            if entry.filled + Decimal(entry.outcome["remaining"]) != Decimal(entry.quantity):
                return True
        return False

    def netting_inputs(self):
        commands = [
            dict(command_id=e.identity, order_id=e.broker_id, side=e.side, resting=e.instruction)
            for e in self.resting_entries
        ]
        commands.extend(self.orders.values())
        unsettled = (
            super().pending()
            or self.reserved_close is not None
            or self.outstanding
            or self.protections
            or self.cancellations
            or any(
                e.active or e.cancellation or e.missing_fills or e.amendment or e.saved != e.outcome
                for e in self.resting_entries
            )
        )
        return commands, self.protections.values(), bool(unsettled)

    def handoff(self):
        super().handoff()
        for entry in self.resting_entries:
            if entry.active:
                self.consumed.add(entry.signal)

    def discard_decisions(self):
        super().discard_decisions()
        self.queue.clear()
        for entry in self.resting_entries:
            entry.replacement = None

    def management_issue(self):
        if self.netting:
            return ""
        if warning := super().management_issue():
            return warning
        rows = self.positions()
        for entry in self.resting_entries:
            totals: dict[str, Decimal] = {}
            for fill in entry.outcome["fills"]:
                key = fill["position_id"]
                totals[key] = totals.get(key, Decimal(0)) + Decimal(fill["quantity"])
            for key, total in totals.items():
                if not position_agrees(dict(side=entry.side), self.instrument, rows, key, total):
                    return "Waiting for a matching broker position"
        return ""

    def decide(self, target):
        if self.netting and not self.netting.accepts_decision(target.boundary_ms):
            return
        self.boundary = target.boundary_ms
        self.decision_epoch = self.epoch
        if self.settings["take_profit"]["mode"] == "strategy" and any(
            requires_tiers(command.order.protection if command.order else command.protection)
            for command in target.commands
        ):
            self.execution.status(TIERS_UNAVAILABLE)
            return
        try:
            self.sizing_inputs = self.capture_valuation()
            self.sizing_error = ""
        except ValueError as exc:
            self.sizing_inputs = None
            self.sizing_error = str(exc)
        for command in target.commands:
            order = command.order
            if order and order.reduce_only and order.order_type == "limit":
                # A position link proves neither execution guarantee. No account
                # mode has demo evidence for both, so never queue or retry this exit.
                try:
                    limit = price(order.resolve_ticks(self.tick).price)
                except ValueError as exc:
                    self.execution.unplaced_exit = str(exc)
                else:
                    self.execution.unplaced_exit = (
                        f"{order.side.value.upper()} at {limit} was not placed. "
                        "The limit price and remaining managed quantity guarantees "
                        "are unverified for this account mode."
                    )
                if self.execution.reason == "Waiting for completed candles":
                    self.execution.status("")
                continue
            self.queue.append(command)
        self.wake.set()

    def account_changed(self):
        super().account_changed()
        for entry in self.resting_entries:
            book = self.runtime.book
            if book and entry.consistent(book, self.instrument):
                entry.track_execution(book)
                if book.order_clients.get(entry.identity) in self.runtime.manual_cancels:
                    self.consumed.add(entry.signal)
            if entry.broker_id in self.runtime.manual_cancels:
                self.consumed.add(entry.signal)
        self.wake.set()

    def reconciled_close(self, book, position, side):
        key = "positions", position
        if key in book.terminal:
            return True
        # History and active rows must cover the same exposure. A streamed deal
        # can arrive before its position, even while a refresh is in flight.
        deals = [d for d in book.view["deals"] if d.get("positionId") == position]
        if not deals or any(
            d["id"] not in book.snapshot_deals
            or d["instrumentId"] != self.instrument
            or d["side"] not in {"BUY", "SELL"}
            or not d.get("orderId")
            or not d["time"]
            or d["time"] > book.snapshot_time
            for d in deals
        ):
            return False
        remaining = Decimal(0)
        for deal in sorted(deals, key=lambda d: (d["time"], d["side"] != side)):
            quantity = Decimal(deal["quantity"])
            remaining += quantity if deal["side"] == side else -quantity
            if quantity <= 0 or remaining < 0:
                return False
        return remaining == 0 and book.updated.get(key, 0) <= max(d["time"] for d in deals)

    def market_blocks_entry(self, group):
        if not group:
            return super().pending()
        return bool(self.unsaved) or any(
            unresolved(order) and not self.acknowledged_sibling(order, group)
            for order in self.orders.values()
        )

    def acknowledged_sibling(self, order, group):
        if order.get("oco_group") != group or order.get("close_id"):
            return False
        book = self.runtime.book
        evidence = command_evidence(order, self.instrument, book.view) if book else None
        if not evidence:
            return False
        identity, history, _, total, terminal = evidence
        quantity = Decimal(order["quantity"])
        # An acknowledgement can admit the other leg, but never override
        # execution evidence that arrived ahead of the deal stream.
        return (
            not total
            and not terminal
            and identity not in book.executed_orders
            and identity not in book.order_outcomes
            and book.order_remaining.get(identity, quantity) == quantity
            and (order["status"] == "pending" or bool(history) or identity in book.order_remaining)
        )

    def flat(self, group=None):
        book = self.runtime.book
        if not book or self.positions() or self.market_blocks_entry(group):
            return False
        for key, command in self.entries.items():
            if not self.reconciled_close(book, key, command["side"]):
                return False
        for entry in self.resting_entries:
            if entry.missing_fills:
                return False
            positions = {
                deal["positionId"]
                for deal in book.view["deals"]
                if entry.matches(deal, self.instrument)
            }
            if any(fill["deal_id"] in book.disputes for fill in entry.outcome["fills"]):
                return False
            if any(not self.reconciled_close(book, position, entry.side) for position in positions):
                return False
        return True

    async def reconcile(self):
        for identity, result in list(self.outstanding.items()):
            await self.record(identity, result)
        if not self.runtime.current_view():
            return
        for entry in list(self.resting_entries):
            await self.observe(entry)
        await self.observe_protections()
        if self.orders:
            await super().reconcile()
        for entry in list(self.resting_entries):
            await self.cleanup(entry)
        while self.queue and self.eligible():
            command = self.queue.popleft()
            try:
                if self.awaiting_sibling(command):
                    require_current_entry(command.effective_at_ms)
                    self.queue.appendleft(command)
                    return
                await self.apply(command)
            except ValueError as exc:
                self.execution.status(str(exc))

    def awaiting_sibling(self, command):
        if command.action != OrderAction.SUBMIT or command.effective_at_ms != self.boundary:
            return False
        group = command.order.oco_group
        if not group or self.triggered(group) or command.effective_at_ms in self.consumed:
            return False
        waiting = self.needs_readback() if command.order.market else self.market_blocks_entry(group)
        if waiting:
            self.execution.status("Waiting for broker confirmation")
            return True
        return any(
            member.oco_group == group and member.outcome["status"] == "unknown"
            for member in self.resting_entries
        )

    async def observe(self, entry):
        book = self.runtime.book
        if not book or not entry.consistent(book, self.instrument, observing=True):
            return
        await self.read_entry(entry)
        if prior := self.cancellations.pop(entry.broker_id, None):
            if prior["status"] == "reserved":
                entry.reserved_cancel = prior
            elif prior["status"] in {"unknown", "pending"}:
                entry.cancellation = prior["command_id"]
            else:
                entry.last_cancel = self.boundary
        if entry.reserved_cancel and (not entry.active or self.retained(entry)):
            identity = entry.reserved_cancel["command_id"]
            entry.reserved_cancel = None
            await self.record(
                identity,
                dict(status="rejected", order_id=entry.broker_id, reason="Entry unavailable"),
            )
        if entry.cancellation and not entry.active:
            await self.record(
                entry.cancellation, dict(status=entry.outcome["status"], order_id=entry.broker_id)
            )
            entry.cancellation = None
        if entry.amendment and self.runtime.book:
            identity, desired, command = entry.amendment
            row = entry.row(self.runtime.book)
            if not entry.active or ("orders", entry.broker_id) in self.runtime.book.terminal:
                await self.record(identity, dict(status="unknown", order_id=entry.broker_id))
                entry.amendment = None
            elif row and Decimal(row["price"]) == Decimal(desired["price"]):
                await self.record(identity, dict(status="accepted", order_id=entry.broker_id))
                entry.instruction = desired
                entry.exit_at = self.exit_time(command)
                entry.group = command.order.replace_group
                entry.flat_only = command.order.only_when_flat
                entry.amendment = None

    async def read_entry(self, entry):
        book = self.runtime.book
        if not book:
            return
        entry.observe(book, self.instrument)
        for fill in entry.outcome["fills"]:
            if self.limit:
                self.count_opening_fill(fill)
            if not self.netting or entry.identity not in self.netting.relinquished:
                self.owned.add(fill["position_id"])
        if entry.executed or entry.outcome["fills"]:
            entry.replacement = None
        if entry.broker_id in self.runtime.manual_cancels:
            self.consumed.add(entry.signal)
        if entry.signal in self.consumed:
            entry.outcome["consumed"] = True
        if entry.saved != entry.outcome:
            saved = deepcopy(entry.outcome)
            await self.record(entry.identity, saved)
            entry.saved = saved

    def market_triggered(self, command):
        if command.get("fills") or command["status"] in {"filled", "partially filled", "rejected"}:
            return True
        # The account stream can confirm execution before the submission returns.
        view = self.runtime.current_view()
        evidence = command_evidence(command, self.instrument, view) if view else None
        return bool(evidence and (evidence[3] or evidence[4]))

    def triggered(self, group, exclude=None):
        if group is None:
            return False
        if any(
            order.get("oco_group") == group and self.market_triggered(order)
            for order in self.orders.values()
        ):
            return True
        return any(
            member is not exclude
            and member.oco_group == group
            and (
                member.outcome["fills"]
                or member.outcome.get("executed_quantity")
                or member.outcome["status"] in {"filled", "rejected"}
            )
            for member in self.resting_entries
        )

    def retained(self, entry):
        return (
            self.execution.retain_entries
            and entry.signal not in self.consumed
            and not self.triggered(entry.oco_group, entry)
        )

    async def cleanup(self, entry):
        if self.execution.stop_pending or self.retained(entry):
            entry.replacement = None
            return
        manual = entry.signal in self.consumed
        if (
            manual
            or self.execution.stopped
            or self.lost_eligibility(entry)
            or self.triggered(entry.oco_group, entry)
        ):
            entry.replacement = None
            if entry.active and entry.broker_id not in self.runtime.manual_cancels:
                await self.cancel(entry, self.boundary)
        elif entry.cancel_at and entry.active:
            await self.cancel(entry, entry.cancel_at)
        elif entry.replacement and not entry.active:
            replacement = entry.replacement
            members = replacement.members
            intact = all(member.replacement is replacement for member in members)
            if intact and any(member.active for member in members):
                return
            for member in members:
                if member.replacement is replacement:
                    member.replacement = None
            if intact and all(self.can_replace(member) for member in members):
                await self.place(replacement.command, replacement.signal, members)

    def lost_eligibility(self, entry):
        if entry.active and self.daily_limit_reached(max(self.latest_open, self.boundary)):
            return True
        return (
            entry.active
            and entry.flat_only
            and not entry.missing_fills
            and not entry.outcome["fills"]
            and not self.flat(entry.oco_group)
        )

    def can_replace(self, entry):
        book = self.runtime.book
        return (
            book
            and entry.signal not in self.consumed
            and entry.broker_id not in self.runtime.manual_cancels
            and entry.outcome["status"] == "cancelled"
            and book.order_outcomes.get(entry.broker_id, "cancelled") == "cancelled"
            and not entry.outcome["fills"]
            and not entry.missing_fills
            and entry.broker_id not in book.executed_orders
            and not any(entry.matches(deal, self.instrument) for deal in book.view["deals"])
        )

    async def apply(self, command):
        key = command.order_id
        if command.action == OrderAction.PROTECT:
            if command.effective_at_ms == self.boundary and self.decision_epoch == self.epoch:
                await self.protect(command)
            return
        successor = next(
            (
                e.replacement
                for e in self.resting_entries
                if e.replacement and e.replacement.command.order_id == key
            ),
            None,
        )
        if successor:
            self.revise_successor(successor, command)
            return
        entry = next((e for e in reversed(self.resting_entries) if e.key == key and e.active), None)
        if command.action == OrderAction.SUBMIT:
            if not any(e.key == key for e in self.resting_entries):
                await self.submit_entry(command)
        elif entry and command.action == OrderAction.CANCEL:
            await self.cancel(entry, command.effective_at_ms)
        elif entry and not entry.cancellation and not entry.cancel_at and not entry.amendment:
            await self.update(entry, command)

    def revise_successor(self, successor, command):
        if command.action == OrderAction.CANCEL:
            for member in successor.members:
                if member.replacement is successor:
                    member.replacement = None
        elif command.action == OrderAction.UPDATE and (
            self.market_allowed(command) if command.order.market else self.specification(command)
        ):
            successor.command = command

    async def submit_entry(self, command):
        boundary = command.effective_at_ms
        if not self.can_place(command, boundary):
            return
        if command.order.market:
            if not self.market_allowed(command):
                return
        elif not self.specification(command):
            return
        group = command.order.replace_group
        members = tuple(e for e in self.resting_entries if group and self.in_group(e, group))
        if not members:
            await self.place(command, boundary)
            return
        if not all(self.available_for_replacement(e) for e in members):
            return
        replacement = Replacement(command, boundary, members)
        for member in members:
            member.replacement = replacement
            if member.active:
                await self.cancel(member, boundary)

    async def reduce_market(self, instruction, members, side, quantity):
        boundary = instruction.effective_at_ms
        # An update can retire an old order, but a flat account has nothing to close.
        if instruction.order.only_when_flat or not self.can_place(instruction, boundary):
            return
        if not all(self.can_replace(member) for member in members):
            return
        for row in self.positions():
            if (
                self.reserved_close
                or self.decision_epoch != self.epoch
                or boundary != self.boundary
                or not self.eligible()
            ):
                return
            if row["side"] == side or row not in self.positions():
                continue
            if any(
                order["close_id"] == row["id"] and unresolved(order)
                for order in self.orders.values()
            ):
                continue
            amount = min(quantity, Decimal(row["quantity"]))
            if amount % Decimal("0.01"):
                raise ValueError("Check reduction against broker precision")
            command = self.command(boundary, side, row)
            command.update(quantity=format(amount, "f"), position_quantity=row["quantity"])
            self.reductions[row["side"]] = (boundary, None)
            await self.submit(command, dict(row), True, None, Decimal(0))
            quantity -= amount
            if not quantity:
                return

    def market_allowed(self, command):
        order = command.order
        if order.expires_at_ms is not None and order.expires_at_ms <= command.effective_at_ms:
            return False
        if order.reduce_only:
            return True
        forbidden = "long_only" if order.side.value.upper() == "SELL" else "short_only"
        return self.settings["allowed_directions"] != forbidden

    async def submit_market(self, command, members=()):
        boundary = command.effective_at_ms
        order = command.order.resolve_ticks(self.tick)
        side = order.side.value.upper()
        if order.expires_at_ms is not None and order.expires_at_ms <= boundary:
            return
        if order.reduce_only:
            await self.reduce_market(command, members, side, Decimal(str(order.quantity)))
            return
        entry = Entry(command.order_id, boundary, side, {})
        committed = self.committed_quantity(entry)

        def allowed():
            return (
                self.can_place(command, boundary)
                and all(self.can_replace(member) for member in members)
                and not self.needs_readback()
                and self.committed_quantity(entry) == committed
            )

        if not allowed():
            return
        if not self.sizing_inputs:
            raise ValueError(self.sizing_error)
        self.target = order.quantity
        self.protection = order.protection
        request = self.command(boundary, side)
        try:
            valuation, required = await self.prepare_entry(
                request, committed=committed, allowed=allowed
            )
        except ArithmeticError:
            raise ValueError("Check entry size and protection against broker precision") from None
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
        if exit_at := self.exit_time(command):
            self.market_exits[request["command_id"]] = exit_at
        if order.oco_group:
            request["oco_group"] = order.oco_group
            await self.while_observing(
                self.submit(request, None, False, valuation, required, allowed=allowed)
            )
        else:
            await self.submit(request, None, False, valuation, required, allowed=allowed)

    def in_group(self, entry, group):
        if entry.replacement:
            return entry.replacement.command.order.replace_group == group
        return entry.active and entry.group == group

    def available_for_replacement(self, entry):
        if entry.signal in self.consumed:
            return False
        pending = entry.replacement
        if not pending:
            return not entry.cancellation and not entry.cancel_at
        return all(member.replacement is pending for member in pending.members)

    def specification(self, command):
        order = command.order.resolve_ticks(self.tick)
        if order.market or order.reduce_only:
            raise ValueError("This demo requires limit or stop entries")
        side = order.side.value.upper()
        direction = self.settings["allowed_directions"]
        if direction == ("long_only" if side == "SELL" else "short_only"):
            return None
        expiry = order.expires_at_ms
        if order.lifetime_bars:
            expiry = (
                command.effective_at_ms + order.lifetime_bars * self.execution.feed.traded.duration
            )
        if self.schedule:
            start = self.boundary - self.boundary % DAY_MS
            cutoff = start + self.schedule.last_entry_minute_utc * MINUTE_MS
            expiry = min(expiry, cutoff) if expiry is not None else cutoff
        if expiry is not None and expiry <= self.boundary:
            return None
        spec: dict[str, str | int] = dict(
            kind="LIMIT" if order.order_type == "limit" else "STOP",
            price=price(order.price),
            **levels(order.protection, self.settings),
        )
        if expiry is not None:
            spec["expiry"] = expiry
        return spec

    async def place(self, command, signal, members=()):
        if command.order.market:
            try:
                await self.submit_market(command, members)
            except ValueError as exc:
                self.execution.status(str(exc))
            return
        if not self.can_place(command, signal):
            return
        spec = self.specification(command)
        if not spec:
            return
        entry = Entry(
            command.order_id,
            signal,
            command.order.side.value.upper(),
            spec,
            group=command.order.replace_group,
            oco_group=command.order.oco_group,
            flat_only=command.order.only_when_flat,
            exit_at=self.exit_time(command),
        )
        prepared = await self.prepare_resting(entry, command.effective_at_ms, spec)
        if not prepared:
            return
        _, result = await self.send(
            entry,
            command.effective_at_ms,
            dict(action="submit", **spec),
            lambda: self.can_place(command, signal)
            and all(self.can_replace(member) for member in members),
            prepared,
        )
        if entry.outcome["status"] == "pending" and not entry.broker_id:
            entry.outcome.update(result)
        self.account_changed()

    def exit_time(self, command):
        times = []
        if self.settings["take_profit"]["mode"] == "strategy" and command.order.strategy_exit_at_ms:
            times.append(command.order.strategy_exit_at_ms)
        if self.schedule:
            times.append(self.schedule.exit_timestamp(command.effective_at_ms))
        return min(times, default=None)

    def can_place(self, command, signal):
        if command.order.market and command.order.reduce_only:
            return (
                self.eligible()
                and not self.reserved_close
                and self.decision_epoch == self.epoch
                and command.effective_at_ms == self.boundary
                and not self.triggered(command.order.oco_group)
                and (
                    command.action == OrderAction.UPDATE
                    or not command.order.only_when_flat
                    or self.flat(command.order.oco_group)
                )
            )
        if (
            self.market_blocks_entry(command.order.oco_group)
            or self.reserved_close
            or self.protections
        ):
            self.execution.status("Waiting for broker confirmation")
            return False
        if reason := self.entry_restriction(command.effective_at_ms):
            self.execution.status(reason)
            return False
        return (
            self.eligible()
            and self.decision_epoch == self.epoch
            and not self.triggered(command.order.oco_group)
            and signal not in self.consumed
            and command.effective_at_ms == self.boundary
            and not any(e.outcome["status"] == "unknown" for e in self.resting_entries)
            and (not command.order.only_when_flat or self.flat(command.order.oco_group))
        )

    async def update(self, entry, command):
        if (
            entry.outcome["fills"]
            or entry.missing_fills
            or not self.can_place(command, entry.signal)
        ):
            return
        if command.order.market:
            if not self.market_allowed(command):
                return
            spec = None
        else:
            spec = self.specification(command)
            if not spec:
                return
        if (
            spec is None
            or spec["kind"] != entry.instruction["kind"]
            or command.order.side.value.upper() != entry.side
            or any(spec.get(k) != entry.instruction.get(k) for k in ("expiry", "stop", "profit"))
        ):
            entry.replacement = Replacement(command, entry.signal, (entry,))
            await self.cancel(entry, command.effective_at_ms)
            return
        await self.change(
            entry, command.effective_at_ms, dict(action="update", **spec), amendment=(spec, command)
        )

    def can_cancel(self, entry):
        view = self.runtime.current_view()
        return (
            view
            and not view.get("stale")
            and self.mode_allowed(view)
            and view["permission"] == "Trading"
            and not self.execution.stop_pending
            and not self.retained(entry)
            and entry.consistent(self.runtime.book, self.instrument)
        )

    async def cancel(self, entry, boundary):
        if entry.cancellation or entry.last_cancel == boundary:
            return
        if not self.can_cancel(entry) or not entry.row(self.runtime.book):
            entry.cancel_at = boundary
            return
        entry.cancel_at = None
        entry.last_cancel = boundary
        await self.change(entry, boundary, dict(action="cancel"))

    async def change(self, entry, boundary, instruction, amendment=None):
        if not self.runtime.current_view() or not (row := entry.row(self.runtime.book)):
            return
        instruction.update(target=row["id"], remaining=row["quantity"])

        def eligible():
            if not self.runtime.current_view() or entry.broker_id in self.runtime.manual_cancels:
                return False
            current = entry.row(self.runtime.book)
            if instruction["action"] == "cancel":
                if (
                    not current
                    or not entry.active
                    or not self.can_cancel(entry)
                    or current["id"] != row["id"]
                    or Decimal(current["quantity"]) > Decimal(row["quantity"])
                ):
                    return False
                instruction["remaining"] = current["quantity"]
                return True
            return (
                current == row
                and amendment is not None
                and self.can_place(amendment[1], entry.signal)
                and not entry.missing_fills
            )

        prepared = None
        if amendment:
            prepared = await self.prepare_resting(entry, boundary, instruction)
            if not prepared:
                return
        identity, result = await self.send(entry, boundary, instruction, eligible, prepared)
        result.pop("orderId", None)
        result["order_id"] = entry.broker_id
        if result["status"] == "rejected":
            entry.replacement = None
        elif amendment:
            entry.amendment = (identity, *amendment)
            self.wake.set()
        else:
            entry.cancellation = identity
        await self.record(identity, result)

    async def protect(self, command):
        epoch = self.epoch
        fields = levels(command.protection.resolve_ticks(self.tick), self.settings)
        if not fields:
            return
        for row in self.positions():
            entry = Entry(row["id"], command.effective_at_ms, row["side"], {})
            instruction = dict(
                action="protect", target=row["id"], remaining=row["quantity"], **fields
            )
            identity, result = await self.send(
                entry,
                command.effective_at_ms,
                instruction,
                lambda row=row: self.epoch == epoch and self.eligible() and row in self.positions(),
            )
            request = self.protections.get(identity)
            if request and result["status"] in {"pending", "unknown"}:
                request.order_id = result.get("order_id")
                self.wake.set()
            elif request:
                del self.protections[identity]
                if self.netting and request.observed and result["status"] == "rejected":
                    self.netting.manual = True
                    self.observe_netting()
            await self.record(identity, result)

    async def observe_protections(self):
        for identity, request in list(self.protections.items()):
            if any(request.matches(row, self.instrument) for row in self.positions()):
                status = "accepted"
                if request.position in self.entries:
                    amended = self.amended_protections.setdefault(request.position, {})
                    for key, field in (("stop", "stopLoss"), ("profit", "takeProfit")):
                        if key in request.fields:
                            amended[field] = request.fields[key]
            elif (
                self.runtime.book and ("positions", request.position) in self.runtime.book.terminal
            ):
                status = "unknown"
            else:
                continue
            await self.record(identity, dict(status=status, order_id=request.order_id))
            del self.protections[identity]

    def withheld(self, entry, instruction):
        if instruction["action"] == "submit" and entry.oco_group:
            if self.triggered(entry.oco_group, entry):
                return dict(status="cancelled", reason="OCO sibling triggered before dispatch")
            if self.execution.retain_entries:
                return dict(status="cancelled", reason="Stopped before dispatch")
        return dict(status="rejected", reason="Account or management changed")

    async def await_response(self, entry, command, generation, eligible):
        async def submit():
            if generation != self.runtime.generation or not eligible():
                return self.withheld(entry, command["resting"])
            instruction = command["resting"]
            if instruction["action"] == "protect":
                fields = {k: instruction[k] for k in ("stop", "profit") if k in instruction}
                self.protections[command["command_id"]] = Protection(
                    instruction["target"], entry.side, fields
                )
            return await self.broker(command)

        return await self.while_observing(submit())

    async def while_observing(self, request):
        response = asyncio.create_task(request)
        response.add_done_callback(lambda _: self.wake.set())
        try:
            while not response.done():
                await self.wake.wait()
                self.wake.clear()
                if not self.runtime.current_view():
                    continue
                observed = []
                for entry in self.resting_entries:
                    if not entry.consistent(self.runtime.book, self.instrument, observing=True):
                        continue
                    try:
                        await self.read_entry(entry)
                        observed.append(entry)
                    except HTTPException:
                        self.execution.status("Checking broker outcome")
                for entry in observed:
                    try:
                        if (
                            self.execution.stopped
                            or (self.netting and self.netting.manual)
                            or self.triggered(entry.oco_group, entry)
                        ):
                            await self.cleanup(entry)
                    except HTTPException:
                        self.execution.status("Checking broker outcome")
            return response.result()
        finally:
            self.wake.set()
            if not response.done():
                response.cancel()
                await asyncio.gather(response, return_exceptions=True)

    def committed_quantity(self, entry):
        if not self.settings.get("max_position_quantity"):
            return Decimal(0)
        positions = {
            row["id"]: Decimal(row["quantity"])
            for row in self.positions()
            if row["side"] == entry.side
        }
        total = sum(positions.values(), Decimal(0))
        for order in self.orders.values():
            if unresolved(order) and not order.get("close_id") and order["side"] == entry.side:
                total += Decimal(order["quantity"])
        for prior in self.resting_entries:
            if prior is entry or prior.side != entry.side:
                continue
            if prior.active or prior.missing_fills:
                total += Decimal(prior.quantity) - prior.filled
            for fill in prior.outcome["fills"]:
                key = fill["position_id"]
                if key not in positions and not self.reconciled_close(
                    self.runtime.book, key, prior.side
                ):
                    total += Decimal(fill["quantity"])
        return total

    async def prepare_resting(self, entry, boundary, instruction):
        try:
            require_current_entry(boundary)
            if not self.sizing_inputs:
                raise ValueError(self.sizing_error)
            generation, view, conversion = self.sizing_inputs
            command = self.command(boundary, entry.side)
            market = await self.broker(dict(command, sizing_check="market"), check=True)
            market.update(conversion=conversion, ask=instruction["price"], bid=instruction["price"])
            quantity, required = size_entry(
                self.settings, 0, entry.side, market, view, committed=self.committed_quantity(entry)
            )
            if entry.quantity and Decimal(entry.quantity) != Decimal(quantity):
                raise ValueError("The resting quantity no longer matches broker limits")
            command.update(quantity=quantity, sizing_check="margin")
            check = await self.broker(command, check=True)
            required = max(required, Decimal(check["margin"]))
            require_margin(view, required)
            require_margin(self.runtime.current_view(), required)
            require_current_entry(boundary)
            if generation != self.runtime.generation or self.boundary != boundary:
                raise ValueError("Account or management changed")
            entry.quantity = quantity
            return view, required
        except ArithmeticError:
            self.execution.status("Check entry size and protection against broker precision")
        except HTTPException as exc:
            self.execution.status(str(exc.detail))
        except ValueError as exc:
            self.execution.status(str(exc))
        return None

    async def read_reservation(self, intent):
        url = self.execution.url.rsplit("/", 1)[0]
        bots = await self.directory.request("GET", url)
        for bot in bots:
            if bot["id"] != self.execution.bot_id:
                continue
            for run in bot.get("history", []):
                if run["execution_id"] != intent["execution_id"]:
                    continue
                for trade in run.get("trades", []):
                    if trade["command_id"] == intent["command_id"]:
                        return trade
        return None

    async def reserve(self, intent):
        delay = 0.25
        ambiguous = False
        while True:
            try:
                return await self.directory.request("POST", self.resting_url, json=intent)
            except HTTPException as error:
                if error.status_code < 500 and not ambiguous:
                    raise
                ambiguous = True
                while True:
                    try:
                        saved = await self.read_reservation(intent)
                        break
                    except HTTPException:
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, 10)
                if saved:
                    return saved
                if error.status_code < 500:
                    raise
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10)

    async def admit(self, intent):
        reservation = await self.reserve(intent)
        if reservation["status"] != "reserved":
            raise HTTPException(409, "Instruction already admitted")
        await self.mark_pending(intent["command_id"])

    async def mark_pending(self, identity):
        # Only the writer that reserved this UUID may cross the dispatch boundary.
        # Retry the durable marker while the broker call is still known to be unsent.
        delay = 0.25
        while True:
            try:
                await self.directory.request(
                    "PATCH", self.resting_url + "/" + identity, json=dict(status="pending")
                )
                return
            except HTTPException as error:
                if error.status_code < 500:
                    raise
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10)

    async def send(self, entry, boundary, instruction, eligible, prepared=None):
        command = dict(
            self.command(boundary, entry.side),
            resting=instruction,
            quantity=entry.quantity or instruction["remaining"],
        )
        identity = str(command["command_id"])
        intent = {
            k: v for k, v in command.items() if k not in ("account_id", "instrument_id", "close_id")
        }
        intent.update(
            execution_id=self.execution.run["execution_id"], entry=entry.key, signal_ms=entry.signal
        )
        intent.update(oco_group=entry.oco_group)
        if prepared:
            view, required = prepared
            intent.update(
                equity=view["equity"], currency=view["currency"], valuation_ms=view["time"]
            )
        generation = self.runtime.generation
        if instruction["action"] == "cancel" and entry.reserved_cancel:
            identity = entry.reserved_cancel["command_id"]
            command.update(command_id=identity, boundary_ms=entry.reserved_cancel["boundary_ms"])
            await self.while_observing(self.mark_pending(identity))
            entry.reserved_cancel = None
        else:
            await self.while_observing(self.admit(dict(intent, reserve_only=True)))
        if instruction["action"] == "submit":
            entry.identity = identity
            entry.saved = deepcopy(entry.outcome)
            self.resting_entries.append(entry)
        if generation != self.runtime.generation or not eligible():
            result = self.withheld(entry, instruction)
        else:
            try:
                if prepared:
                    require_current_entry(boundary)
                    require_margin(self.runtime.current_view(), prepared[1])
                result = await self.await_response(entry, command, generation, eligible)
            except ValueError as exc:
                result = dict(status="rejected", reason=str(exc))
            except HTTPException as exc:
                result = dict(
                    status="rejected" if exc.status_code == 409 else "unknown",
                    reason=str(exc.detail),
                )
        if result["status"] == "rejected":
            self.execution.status(result.get("reason", "Broker rejected order"))
        elif result["status"] == "unknown":
            self.execution.status("Checking broker outcome")
        else:
            self.execution.status("")
        return identity, result

    async def record(self, identity, result):
        self.outstanding[identity] = result
        await self.directory.request("PATCH", self.resting_url + "/" + identity, json=result)
        del self.outstanding[identity]
        self.execution.notify()
