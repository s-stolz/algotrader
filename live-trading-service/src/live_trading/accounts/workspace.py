"""One account writer. Redis retains facts while HTTP snapshots are in flight."""

import asyncio
import logging
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import cast

from redis.asyncio import Redis

from live_trading.accounts.valuation import Valuation
from live_trading.recovery.command_recovery import StoppedCommands

Baseline = Callable[[str], Awaitable[dict]]
Batch = list[tuple[str, dict[str, str]]]
logger = logging.getLogger(__name__)
ACCOUNT_READY_SECONDS = 8


class ContinuityError(RuntimeError):
    """The account must be joined again from authoritative broker history."""


@dataclass
class Evidence:
    disputed_deals: dict[str, set[tuple[str | None, str | None]]] = field(default_factory=dict)
    streamed_deals: set[str] = field(default_factory=set)
    terminal: set[tuple[str, str]] = field(default_factory=set)
    order_clients: dict[str, str] = field(default_factory=dict)
    order_outcomes: dict[str, str] = field(default_factory=dict)
    executed_orders: dict[str, Decimal] = field(default_factory=dict)
    observed: dict[tuple[str, str], dict] = field(default_factory=dict)
    updated: dict[tuple[str, str], int] = field(default_factory=dict)


class Book:
    def __init__(self, snapshot: dict, confirmed: dict[str, dict], evidence: Evidence):
        self.terminal = evidence.terminal
        self.view = deepcopy(snapshot)
        # Keep the last active quantity even when removal arrives in the same batch.
        self.order_remaining = {row["id"]: Decimal(row["quantity"]) for row in self.view["orders"]}
        self.index_order_history(evidence)
        self.snapshot_time = snapshot["time"]
        baseline = self.view.pop("valuation", None)
        self.estimate = Valuation(self.view, baseline) if baseline else None
        self.view.pop("historyFrom", None)
        self.symbols = self.view.pop("symbols")
        self.balance_version = self.view.pop("balanceVersion", 0)
        self.session = self.view.pop("session")
        self.cursor = self.view.pop("cursor")
        self.observed = evidence.observed
        self.updated = evidence.updated
        self.versions = {
            "orders": self.view.pop("orderUpdates", {}),
            "positions": self.view.pop("positionUpdates", {}),
        }
        # A later full position event replaces the snapshot protections with the row.
        protections = self.view.pop("protections", {})
        for row in self.view["positions"]:
            for price_key in ("stopLoss", "takeProfit"):
                value = protections.get(row["id"], {}).get(price_key)
                if value is not None:
                    if row.get(price_key) not in (None, value):
                        raise ContinuityError("Conflicting broker protection in snapshot")
                    row[price_key] = value
        self.snapshot_rows = {
            (collection, row["id"]): row
            for collection in self.versions
            for row in self.view[collection]
        }
        # Broker history can lag execution events. Keep confirmed fills within the drawer window.
        cutoff = self.view["time"] - 7 * 86400000
        self.deals = {key: row for key, row in confirmed.items() if (row["time"] or 0) >= cutoff}
        self.disputes = deepcopy(evidence.disputed_deals)
        self.view["disputedDeals"] = self.disputes
        self.streamed = evidence.streamed_deals.intersection(self.deals)
        # Only an explicit history row can settle an earlier dispute. Compare
        # any overlapping stream evidence before accepting that history.
        self.snapshot_deals = {deal["id"] for deal in self.view["deals"]}
        for identity in self.snapshot_deals:
            self.disputes.pop(identity, None)
            if identity not in self.streamed:
                self.deals.pop(identity, None)
            self.streamed.discard(identity)
        for deal in self.view["deals"]:
            self.merge_deal(deal)
        self.view["deals"] = sorted(
            self.deals.values(), key=lambda row: row["time"] or 0, reverse=True
        )

    def index_order_history(self, evidence):
        # A contradictory history row can be corrected on the next read.
        # Only streamed facts survive replacement of this snapshot.
        self.evidence = evidence
        self.order_clients = evidence.order_clients.copy()
        self.order_outcomes = evidence.order_outcomes.copy()
        self.executed_orders = evidence.executed_orders.copy()
        for order in self.view.get("orderHistory", []):
            status = order["status"].removeprefix("ORDER_STATUS_").lower()
            self.observe_order(dict(order, kind="history", status=status))

        # Reconciliation reads active orders after history, so a new order may only appear here.
        for row in self.view["orders"]:
            if client := row.get("clientOrderId"):
                self.order_clients[client] = row["id"]

    def has_same_quote_inputs(self, baseline: dict | None) -> bool:
        if not baseline or not self.estimate:
            return not baseline and not self.estimate
        quote_from = baseline.get("quoteFrom", 0)
        return self.estimate.routes == baseline["routes"] and self.estimate.quote_from == quote_from

    def discard_disputed_rows(self) -> bool:
        # Compare the final replay state, since multiple partial fills can share a timestamp.
        disputed = False
        for key, original in self.snapshot_rows.items():
            collection, identity = key
            version = self.versions[collection].get(identity)
            observed = self.observed.get(key)
            if (
                version
                and version == self.updated.get(key)
                and observed
                and not self.same_exposure(original, observed)
            ):
                # Keep the version floor, but let a fresh broker read settle this tie.
                del self.observed[key]
                disputed = True
        self.snapshot_rows.clear()
        return disputed

    def check_reconciliation(self) -> None:
        if self.discard_disputed_rows():
            raise ContinuityError("Broker and stream disagree at the same time")
        for collection, versions in self.versions.items():
            for row in self.view[collection]:
                key = collection, row["id"]
                if key in self.terminal:
                    raise ContinuityError("Snapshot still contains a terminal record")
                version = versions.get(row["id"], 0)
                previous = self.observed.get(key)
                if version > self.updated.get(key, 0) or (
                    version and not previous and version == self.updated.get(key)
                ):
                    self.observed[key] = row
                    self.updated[key] = version
                elif key in self.updated and (
                    not previous or not self.same_exposure(previous, row)
                ):
                    raise ContinuityError("Snapshot conflicts with confirmed exposure")

    @staticmethod
    def same_exposure(previous: dict, row: dict) -> bool:
        return all(
            previous.get(k) == row.get(k)
            for k in ("instrumentId", "side", "quantity", "price", "stopLoss", "takeProfit")
        )

    def apply(self, fact: dict[str, str]) -> dict | None:
        kind = fact["kind"]
        if kind == "checkpoint":
            return None
        if kind == "balance":
            version = int(fact["version"])
            if version and version <= self.balance_version:
                return None
            self.balance_version = version
            self.view["balance"] = fact["balance"]
            return {"kind": kind, "balance": fact["balance"]}
        if kind == "deal":
            return self.fill(fact)
        if kind not in {"order", "position", "removeOrder", "removePosition"}:
            raise ContinuityError
        return self.change(fact)

    @staticmethod
    def same_deal(previous: dict, row: dict) -> bool:
        for key in ("orderId", "positionId", "instrumentId", "side", "time"):
            if previous.get(key) != row.get(key):
                return False
        for key in ("quantity", "price"):
            if previous.get(key) != row.get(key) and (
                not previous.get(key)
                or not row.get(key)
                or Decimal(previous[key]) != Decimal(row[key])
            ):
                return False
        return not (
            previous.get("clientOrderId")
            and row.get("clientOrderId")
            and previous["clientOrderId"] != row["clientOrderId"]
        )

    def merge_deal(self, row: dict) -> bool:
        identity = row["id"]
        prior = self.deals.get(identity)
        if identity in self.disputes or (prior and not self.same_deal(prior, row)):
            disputed = self.disputes.setdefault(identity, set())
            for version in (prior, row):
                if version:
                    disputed.add((version.get("orderId"), version.get("clientOrderId")))
            self.deals.pop(identity, None)
            return False
        if prior:
            if row.get("protectionExit"):
                prior["protectionExit"] = row["protectionExit"]
            if row.get("clientOrderId") and not prior.get("clientOrderId"):
                prior["clientOrderId"] = row["clientOrderId"]
            return False
        self.deals[identity] = row
        return True

    def fill(self, fact: dict[str, str]) -> dict | None:
        row = self.activity(fact)
        change = {"kind": "deal", **row}
        fields = ("orderId", "positionId", "clientOrderId", "protectionExit")
        row.update({k: fact[k] for k in fields if k in fact})
        identity = row["id"]
        self.streamed.add(identity)
        if not self.merge_deal(row):
            if identity in self.disputes:
                self.view["deals"] = [d for d in self.view["deals"] if d["id"] != identity]
                return {"kind": "reset"}
            return None
        for collection, identity in (("orders", "orderId"), ("positions", "positionId")):
            key = collection, fact[identity]
            if int(fact["time"]) >= self.updated.get(key, 0):
                self.observed.pop(key, None)
                self.updated[key] = int(fact["time"])
        self.view["deals"].insert(0, row)
        return change

    def change(self, fact: dict[str, str]) -> dict | None:
        kind = fact["kind"]
        collection = "orders" if kind in {"order", "removeOrder"} else "positions"
        key = collection, fact["id"]
        timestamp = int(fact.get("time", 0))
        if not timestamp:
            raise ContinuityError
        self.observe_order(fact)
        if kind.startswith("remove"):
            # A terminal ID cannot be revived by a late update, even in the same millisecond.
            self.terminal.add(key)
        elif key in self.terminal or timestamp < max(
            self.snapshot_time,
            self.updated.get(key, 0),
            self.versions[collection].get(fact["id"], 0),
        ):
            return None
        rows = [r for r in self.view[collection] if r["id"] != fact["id"]]
        if kind.startswith("remove"):
            self.updated.pop(key, None)
            self.observed.pop(key, None)
            if kind == "removeOrder" and len(rows) < len(self.view[collection]):
                # Removal cannot confirm the outcome in history read before the active book.
                self.view.setdefault("removedActiveOrders", set()).add(fact["id"])
            self.view[collection] = rows
            return {"kind": kind, "id": fact["id"]}
        row = self.activity(fact)
        if kind == "position":
            row.update({k: fact[k] for k in ("stopLoss", "takeProfit") if k in fact})
        previous = self.observed.get(key)
        if previous and self.updated[key] == timestamp:
            if not self.same_exposure(previous, row):
                raise ContinuityError("Conflicting broker updates at the same time")
            if previous in self.view[collection]:
                return None
        self.updated[key] = timestamp
        self.observed[key] = row
        rows.insert(0, row)
        self.view[collection] = rows
        change = {"kind": kind, **row}
        row.update({k: fact[k] for k in ("clientOrderId",) if k in fact})
        return change

    def observe_order(self, fact):
        kind = fact["kind"]
        if kind not in {"order", "removeOrder", "history"}:
            return
        identity = fact["id"]
        if client := fact.get("clientOrderId"):
            self.order_clients[client] = identity
            if kind != "history":
                self.evidence.order_clients[client] = identity
        if kind == "order":
            remaining = Decimal(fact["quantity"])
            self.order_remaining[identity] = min(
                self.order_remaining.get(identity, remaining), remaining
            )
            return
        status = fact.get("status")
        quantity = Decimal(fact.get("executedQuantity", "0"))
        for target in (self,) if kind == "history" else (self, self.evidence):
            if (
                status in {"expired", "cancelled", "filled", "rejected"}
                and target.order_outcomes.get(identity) != "filled"
            ):
                target.order_outcomes[identity] = status
            if quantity > 0:
                target.executed_orders[identity] = max(
                    target.executed_orders.get(identity, Decimal(0)), quantity
                )

    def activity(self, fact: dict[str, str]) -> dict:
        return dict(
            id=fact["id"],
            instrumentId=fact["instrumentId"],
            symbol=self.symbols.get(fact["instrumentId"], fact["instrumentId"]),
            side=fact["side"],
            quantity=fact["quantity"],
            price=fact.get("price"),
            time=int(fact["time"]),
        )


@dataclass
class Action:
    record: dict
    admission: asyncio.Future[str | None] | None = None


@dataclass
class Join:
    snapshot: dict
    reply: asyncio.Future[dict]
    refresh: bool
    manual_cancels: tuple[str, ...] = ()


@dataclass
class Delivery:
    generation: int
    batch: Batch | Exception
    checked_at: float


@dataclass
class Publication:
    generation: int
    changes: list[dict]
    invalidate: bool = False


@dataclass
class Published:
    publication: Publication
    cursor: str | None | Exception


@dataclass
class Decision:
    dispatch: Callable[[dict | None], None]


class Runtime:
    def __init__(
        self, broker: Redis, workspace: Redis, route: str, limit: int, baseline: Baseline | None
    ):
        self.broker = broker
        self.workspace = workspace
        self.route = route
        self.baseline = baseline
        self.recovery: asyncio.Task | None = None
        self.retained: dict | None = None
        self.quotes: asyncio.Task | None = None
        self.display: asyncio.TimerHandle | None = None
        self.last_display = 0.0
        self.source = "account-events:v1:" + route
        self.target = "workspace:v1:" + route
        self.limit = limit
        self.inbox: asyncio.Queue[Join | Delivery | Published | Decision | Action] = asyncio.Queue(
            64
        )
        self.writer = asyncio.create_task(self.run())
        self.reader: asyncio.Task | None = None
        self.publisher: asyncio.Task | None = None
        self.pending: deque[Publication] = deque()
        self.waiting: list[Join] = []
        self.generation = 0
        self.loading = False
        self.book: Book | None = None
        self.last_account_check = 0.0
        self.reconciled_at: int | None = None
        self.confirmed: dict[str, dict] = {}
        self.evidence = Evidence()
        self.netting_listeners: set[Callable[[Book], None]] = set()
        self.listeners: set[Callable[[], None]] = set()
        self.manual_cancels: set[str] = set()
        self.stopped_commands = StoppedCommands(self)
        self.demo_tasks: dict[asyncio.Task, asyncio.Event] = {}
        self.closing = False
        self.executions: set[int] = set()
        self.pending_actions: set[str] = set()
        self.last_join = asyncio.get_running_loop().time()
        self.manual_closes: dict[str, tuple[str, Decimal]] = {}

    def current_view(self):
        if not self.book or self.loading:
            return None
        if self.book.estimate:
            return {**self.book.view, **self.book.estimate.current()}
        return self.book.view

    def bot_changed(self, bot_id: int):
        if self.book and not self.loading:
            try:
                self.enqueue(Publication(self.generation, [{"kind": "bot", "id": str(bot_id)}]))
            except ContinuityError:
                self.invalidate()

    async def run(self) -> None:
        while True:
            message = await self.inbox.get()
            try:
                if isinstance(message, Decision):
                    message.dispatch(self.current_view())
                elif isinstance(message, Join):
                    self.join(message)
                elif isinstance(message, Action):
                    self.action(message)
                elif isinstance(message, Published):
                    self.published(message)
                elif message.generation == self.generation and self.book:
                    self.deliver(self.book, message.batch)
                    self.last_account_check = message.checked_at
                self.reply_if_ready()
            except Exception:
                logger.warning("Lost continuity for %s", self.source, exc_info=True)
                self.invalidate()
                if (
                    isinstance(message, Action)
                    and message.admission
                    and not message.admission.done()
                ):
                    message.admission.set_result("Account is reconnecting.")

    def action(self, message: Action) -> None:
        record = message.record
        if message.admission:
            if message.admission.done():
                return
            reason = self.blocked_reason(record)
            if reason:
                message.admission.set_result(reason)
                return
        if record["action"] == "cancel" and (message.admission or record["status"] == "confirmed"):
            self.manual_cancels.add(record["targetId"])
            for listener in self.listeners:
                listener()
        self.track_action(record, message.admission is not None)
        self.track_close(message)
        if self.book and not self.loading:
            fields = ("commandId", "action", "targetId", "status", "reason")
            change = {k: record[k] for k in fields if k in record}
            self.enqueue(Publication(self.generation, [{"kind": "action", **change}]))
        if message.admission:
            message.admission.set_result(None)

    def track_close(self, message):
        record = message.record
        if record["action"] == "close":
            target = record["targetId"]
            if message.admission:
                remaining = Decimal(record["remaining"]) - Decimal(record["quantity"])
                self.manual_closes[target] = (record["commandId"], remaining)
                for listener in self.listeners:
                    listener()
            elif (
                record["status"] == "rejected"
                and target in self.manual_closes
                and self.manual_closes[target][0] == record["commandId"]
            ):
                del self.manual_closes[target]

    def track_action(self, record, admitted):
        if admitted or record.get("status") in {"pending", "unknown"}:
            self.pending_actions.add(record["commandId"])
        else:
            self.pending_actions.discard(record["commandId"])

    def blocked_reason(self, record: dict) -> str | None:
        if not self.book or self.loading:
            return "Account is reconnecting."
        view = self.book.view
        if view["permission"] != "Trading":
            return "Trading permission required."
        # Empty polls verify the broker session even when no valuation changes.
        if time.monotonic() - self.last_account_check >= ACCOUNT_READY_SECONDS:
            return "Refresh the account before trading."
        rows = view["positions" if record["action"] == "close" else "orders"]
        if not any(
            row["id"] == record["targetId"]
            and row["instrumentId"] == record["instrumentId"]
            and row["side"] == record["side"]
            and Decimal(row["quantity"]) == Decimal(record["remaining"])
            for row in rows
        ):
            return "Account row changed. Refresh and review the current size."
        return None

    def join(self, request: Join) -> None:
        if request.reply.done():
            return
        if (
            self.book
            and not request.refresh
            and self.book.session == request.snapshot["session"]
            and self.book.has_same_quote_inputs(request.snapshot.get("valuation"))
            and self.book.view.get("currency") == request.snapshot.get("currency")
            and self.book.view.get("permission") == request.snapshot.get("permission")
        ):
            self.waiting.append(request)
            return
        self.stop_reader()
        self.reject_waiters()
        self.waiting.append(request)
        end = request.snapshot["time"]
        start = request.snapshot.get("historyFrom", end - 7 * 86400000)
        boundary = self.reconciled_at if self.reconciled_at is not None else end
        if request.snapshot.get("moreDeals") or not start <= boundary <= end:
            raise ContinuityError("Incomplete account history")
        if self.book and self.book.estimate:
            self.retained = dict(self.book.estimate.current(), stale=True)
        self.manual_cancels.update(request.manual_cancels)
        self.book = Book(request.snapshot, self.confirmed, self.evidence)
        self.loading = True
        self.reader = asyncio.create_task(
            self.read(self.generation, self.book.cursor, self.book.session)
        )

    def reply_if_ready(self) -> None:
        if not self.waiting or self.pending:
            return
        view = self.current_view()
        if view is None:
            return
        for request in self.waiting:
            if not request.reply.done():
                request.reply.set_result(deepcopy(view))
        self.waiting.clear()

    def reject_waiters(self) -> None:
        for request in self.waiting:
            if not request.reply.done():
                request.reply.set_exception(ContinuityError())
        self.waiting.clear()

    def schedule_display(self):
        if not self.display:
            loop = asyncio.get_running_loop()
            self.display = loop.call_at(
                max(loop.time(), self.last_display + 0.25), self.send_display
            )

    def send_display(self):
        self.display = None
        if self.book and self.book.estimate:
            if self.pending or asyncio.get_running_loop().time() < self.last_display + 0.25:
                self.display = asyncio.get_running_loop().call_later(0.025, self.send_display)
                return
            fields = self.book.estimate.current()
            fields["stale"] = int(fields["stale"])
            self.enqueue(Publication(self.generation, [{"kind": "valuation", **fields}]))

    def stop_reader(self) -> None:
        if self.display:
            self.display.cancel()
            self.display = None
        if self.quotes:
            self.quotes.cancel()
        self.generation += 1
        if self.reader:
            self.reader.cancel()

    def invalidate(self) -> None:
        self.stop_reader()
        if self.book and self.book.estimate:
            self.retained = dict(self.book.estimate.current(), stale=True)
            self.recover()
        if self.book and self.loading:
            self.book.discard_disputed_rows()
        self.book = None
        for listener in self.listeners:
            listener()
        self.pending.clear()
        self.enqueue(Publication(self.generation, [{"kind": "reset"}], invalidate=True))
        self.reject_waiters()

    def recover(self, refresh=False):
        if self.baseline and (not self.recovery or self.recovery.done()):
            self.recovery = asyncio.create_task(self.reconcile(self.baseline, refresh))

    async def reconcile(self, baseline: Baseline, refresh=False):
        delay = 1
        while refresh or not self.book or (self.book.estimate and self.book.estimate.dirty):
            generation = self.generation
            try:
                snapshot = await baseline(self.route)
                if self.generation != generation:
                    continue
                reply = asyncio.get_running_loop().create_future()
                await self.inbox.put(Join(snapshot, reply, True))
                await reply
                refresh = False
            except Exception:
                logger.warning("Account valuation recovery failed for %s", self.route)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def read(self, generation: int, cursor: str, session: str) -> None:
        checked_at = time.monotonic()
        try:
            buffered = cast(Batch, await self.broker.xrange(self.source, min=cursor, count=1026))
            if not buffered or buffered[0][0] != cursor or len(buffered) > 1025:
                raise ContinuityError
            if await self.broker.get(self.source + ":session") != session:
                raise ContinuityError
            await self.inbox.put(Delivery(generation, buffered[1:], checked_at))
            cursor = buffered[-1][0]
            while True:
                checked_at = time.monotonic()
                result = cast(
                    list[tuple[str, Batch]],
                    await self.broker.xread({self.source: cursor}, count=128, block=1500),
                )
                if not await self.broker.xrange(self.source, min=cursor, max=cursor):
                    raise ContinuityError
                if await self.broker.get(self.source + ":session") != session:
                    raise ContinuityError
                batch = result[0][1] if result else []
                if batch:
                    cursor = batch[-1][0]
                await self.inbox.put(Delivery(generation, batch, checked_at))
        except Exception as exc:
            await self.inbox.put(Delivery(generation, exc, checked_at))

    def deliver(self, book: Book, batch: Batch | Exception) -> None:
        if isinstance(batch, Exception):
            raise batch
        # A disputed row invalidates readiness, but cannot invalidate confirmed deals.
        self.evidence.disputed_deals = book.disputes
        self.evidence.streamed_deals = book.streamed
        self.confirmed = book.deals
        changes = self.apply_batch(book, batch)
        if self.loading:
            book.check_reconciliation()
            self.loading = False
            if book.estimate:
                self.quotes = asyncio.create_task(
                    book.estimate.follow(self.broker, self.route, self.schedule_display)
                )
            changes = [{"kind": "reset"}]
        # A close acknowledgement may precede the position change or its recovery by reset.
        if self.manual_closes and changes:
            quantities = {row["id"]: Decimal(row["quantity"]) for row in book.view["positions"]}
            for target, (_, remaining) in list(self.manual_closes.items()):
                if quantities.get(target, 0) <= remaining:
                    del self.manual_closes[target]
        if changes:
            for listener in self.listeners:
                listener()
        self.enqueue(Publication(self.generation, changes))

    def apply_fact(self, book: Book, fact: dict) -> dict | None:
        # Buffered changes can hide an opening position or a short-lived order.
        replaces_position = (
            fact["kind"] in {"position", "removePosition"}
            and ("positions", fact["id"]) in book.snapshot_rows
        )
        removes_order = fact["kind"] == "removeOrder" and any(
            row["id"] == fact["id"] for row in book.view["orders"]
        )
        if replaces_position or removes_order:
            for listener in self.netting_listeners:
                listener(book)
        change = book.apply(fact)
        if change and change["kind"] in {"position", "removePosition"}:
            # A later row in this batch can undo an external change.
            for listener in self.netting_listeners:
                listener(book)
        return change

    def apply_batch(self, book: Book, batch: Batch) -> list[dict]:
        changes = []
        estimate = book.estimate
        financial = False
        for _, fact in batch:
            if fact["kind"] in {"costs", "margin"}:
                if estimate:
                    if fact["kind"] == "costs":
                        estimate.dirty = True
                    else:
                        estimate.margin(fact)
                    financial = True
                continue
            change = self.apply_fact(book, fact)
            if change:
                if change["kind"] == "reset":
                    changes = [
                        c for c in changes if c.get("id") != fact["id"] or c["kind"] != "deal"
                    ]
                changes.append(change)
                financial |= change["kind"] == "balance"
            exposure_changed = change and change["kind"] in {"deal", "position", "removePosition"}
            reports_costs = fact["kind"] == "deal" and ("commission" in fact or "swap" in fact)
            if estimate and (exposure_changed or reports_costs):
                estimate.dirty = True
                financial = True
        if estimate and financial:
            estimate.update()
            self.schedule_display()
            if estimate.dirty:
                self.recover()
        return changes

    def enqueue(self, publication: Publication) -> None:
        if len(self.pending) >= 64:
            raise ContinuityError("Workspace publication backlog")
        self.pending.append(publication)
        if not self.publisher:
            self.publisher = asyncio.create_task(self.publish(publication))

    async def publish(self, publication: Publication) -> None:
        cursor: str | None | Exception = None
        try:
            if publication.invalidate:
                await self.workspace.delete(self.target + ":ready")
            for change in publication.changes:
                fields = {k: str(v) for k, v in change.items() if v is not None}
                cursor = cast(
                    str,
                    await self.workspace.xadd(
                        self.target, {**fields}, maxlen=self.limit, approximate=True
                    ),
                )
                if change["kind"] == "valuation":
                    self.last_display = asyncio.get_running_loop().time()
            if not publication.invalidate and publication.generation == self.generation:
                await self.workspace.set(self.target + ":ready", "1", ex=ACCOUNT_READY_SECONDS)
        except Exception as exc:
            cursor = exc
        await self.inbox.put(Published(publication, cursor))

    def published(self, result: Published) -> None:
        self.publisher = None
        if self.pending[0] is result.publication:
            self.pending.popleft()
            if result.publication.generation == self.generation and self.book:
                if isinstance(result.cursor, Exception):
                    raise result.cursor
                if result.cursor:
                    self.book.view["cursor"] = result.cursor
                self.reconciled_at = self.book.snapshot_time
        if self.pending:
            self.publisher = asyncio.create_task(self.publish(self.pending[0]))

    async def close(self):
        self.closing = True
        if self.demo_tasks:
            for wake in self.demo_tasks.values():
                wake.set()
            # Bound in-flight requests. Restart reconciles ambiguous broker outcomes.
            _, unfinished = await asyncio.wait(list(self.demo_tasks), timeout=10)
            if unfinished:
                logger.warning("Timed out saving Bot commands during shutdown")
        self.stop_reader()
        tasks = [
            task
            for task in (self.writer, self.reader, self.publisher, self.quotes, self.recovery)
            if task
        ]
        tasks.extend(self.demo_tasks)
        if self.stopped_commands.task:
            tasks.append(self.stopped_commands.task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.reject_waiters()


class Supervisor:
    def __init__(
        self, broker: Redis, workspace: Redis, limit: int = 1000, *, idle_seconds: float = 30
    ):
        self.idle_seconds = idle_seconds
        self.holds: Counter[str] = Counter()
        self.monitors: set[asyncio.Task] = set()
        self.baseline: Baseline | None = None
        self.runtimes: dict[str, Runtime] = {}
        self.broker = broker
        self.workspace = workspace
        self.limit = limit

    @contextmanager
    def hold(self, environment: str, account_id: str):
        route = f"{environment}:{account_id}"
        self.holds[route] += 1
        try:
            yield
        finally:
            self.holds[route] -= 1
            if not self.holds[route]:
                del self.holds[route]

    def idle(self, runtime: Runtime) -> bool:
        return (
            asyncio.get_running_loop().time() - runtime.last_join >= self.idle_seconds
            and not self.holds[runtime.route]
            and not runtime.executions
            and not runtime.listeners
            and not runtime.demo_tasks
            and not runtime.stopped_commands.commands
            and not runtime.pending_actions
            and not runtime.manual_closes
            and not runtime.pending
            and not runtime.waiting
            and runtime.inbox.empty()
        )

    async def retire_when_idle(self, runtime: Runtime):
        while True:
            await asyncio.sleep(self.idle_seconds)
            if not self.idle(runtime):
                continue
            try:
                viewed = await self.workspace.get(runtime.target + ":viewed")
            except Exception:
                logger.warning("Cannot check workspace viewers for %s", runtime.route)
                continue
            # A Start or join can arrive while Redis is answering.
            if not viewed and self.idle(runtime):
                del self.runtimes[runtime.route]
                await runtime.close()
                return

    def valuation(self, environment: str, account_id: str) -> dict:
        runtime = self.runtimes.get(f"{environment}:{account_id}")
        if runtime and (runtime.loading or not runtime.book) and runtime.retained:
            return dict(runtime.retained)
        if not runtime or runtime.loading or not runtime.book or not runtime.book.estimate:
            raise ContinuityError("No account valuation")
        return runtime.book.estimate.current()

    async def admit_action(self, record: dict) -> str | None:
        runtime = self.runtimes.get(f"{record['environment']}:{record['accountId']}")
        if not runtime:
            return "Account unavailable. Refresh before trading."
        reply = asyncio.get_running_loop().create_future()
        async with asyncio.timeout(5):
            await runtime.inbox.put(Action(record, reply))
            return await reply

    async def report_action(self, record: dict) -> None:
        runtime = self.runtimes.get(f"{record['environment']}:{record['accountId']}")
        if runtime:
            await runtime.inbox.put(Action(record))

    def history_boundary(self, environment: str, account_id: str) -> int | None:
        runtime = self.runtimes.get(f"{environment}:{account_id}")
        return runtime.reconciled_at if runtime else None

    async def join(
        self, snapshot: dict, refresh: bool = False, *, manual_cancels: tuple[str, ...] = ()
    ) -> dict:
        route = f"{snapshot['environment']}:{snapshot['accountId']}"
        if route not in self.runtimes:
            self.runtimes[route] = Runtime(
                self.broker, self.workspace, route, self.limit, self.baseline
            )
            monitor = asyncio.create_task(self.retire_when_idle(self.runtimes[route]))
            self.monitors.add(monitor)
            monitor.add_done_callback(self.monitors.discard)
        runtime = self.runtimes[route]
        runtime.last_join = asyncio.get_running_loop().time()
        reply = asyncio.get_running_loop().create_future()
        request = Join(snapshot, reply, refresh, manual_cancels)
        async with asyncio.timeout(12):
            await runtime.inbox.put(request)
            return await request.reply

    async def close(self):
        for monitor in self.monitors:
            monitor.cancel()
        await asyncio.gather(*self.monitors, return_exceptions=True)
        await asyncio.gather(*(runtime.close() for runtime in self.runtimes.values()))
        await self.broker.aclose()
        await self.workspace.aclose()
