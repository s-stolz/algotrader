"""One account writer. Redis retains facts while HTTP snapshots are in flight."""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import cast

from redis.asyncio import Redis

Batch = list[tuple[str, dict[str, str]]]
logger = logging.getLogger(__name__)


class ContinuityError(RuntimeError):
    """The account must be joined again from authoritative broker history."""


@dataclass
class Evidence:
    terminal: set[tuple[str, str]] = field(default_factory=set)
    observed: dict[tuple[str, str], dict] = field(default_factory=dict)
    updated: dict[tuple[str, str], int] = field(default_factory=dict)


class Book:
    def __init__(self, snapshot: dict, confirmed: dict[str, dict], evidence: Evidence):
        self.terminal = evidence.terminal
        self.view = deepcopy(snapshot)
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
        self.snapshot_rows = {
            (collection, row["id"]): row
            for collection in self.versions
            for row in self.view[collection]
        }
        # Broker history can lag execution events. Keep confirmed fills within the drawer window.
        cutoff = self.view["time"] - 7 * 86400000
        self.deals = {key: row for key, row in confirmed.items() if (row["time"] or 0) >= cutoff}
        self.deals.update({d["id"]: d for d in self.view["deals"]})
        self.view["deals"] = sorted(
            self.deals.values(), key=lambda row: row["time"] or 0, reverse=True
        )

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
            previous.get(k) == row.get(k) for k in ("instrumentId", "side", "quantity", "price")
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

    def fill(self, fact: dict[str, str]) -> dict | None:
        if fact["id"] in self.deals:
            return None
        for collection, identity in (("orders", "orderId"), ("positions", "positionId")):
            key = collection, fact[identity]
            if int(fact["time"]) >= self.updated.get(key, 0):
                self.observed.pop(key, None)
                self.updated[key] = int(fact["time"])
        row = self.activity(fact)
        self.deals[row["id"]] = row
        self.view["deals"].insert(0, row)
        return {"kind": "deal", **row}

    def change(self, fact: dict[str, str]) -> dict | None:
        kind = fact["kind"]
        collection = "orders" if kind in {"order", "removeOrder"} else "positions"
        key = collection, fact["id"]
        timestamp = int(fact.get("time", 0))
        if not timestamp:
            raise ContinuityError
        if kind.startswith("remove"):
            # A terminal ID cannot be revived by a late update, even in the same millisecond.
            self.terminal.add(key)
        elif key in self.terminal or timestamp < max(
            self.view["time"],
            self.updated.get(key, 0),
            self.versions[collection].get(fact["id"], 0),
        ):
            return None
        rows = [r for r in self.view[collection] if r["id"] != fact["id"]]
        if kind.startswith("remove"):
            self.updated.pop(key, None)
            self.observed.pop(key, None)
            self.view[collection] = rows
            return {"kind": kind, "id": fact["id"]}
        row = self.activity(fact)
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
        return {"kind": kind, **row}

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


@dataclass
class Delivery:
    generation: int
    batch: Batch | Exception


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
    def __init__(self, broker: Redis, workspace: Redis, route: str, limit: int):
        self.broker = broker
        self.workspace = workspace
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
        self.reconciled_at: int | None = None
        self.confirmed: dict[str, dict] = {}
        self.evidence = Evidence()

    def current_view(self):
        return self.book.view if self.book and not self.loading else None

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
        if self.book and not self.loading:
            fields = ("commandId", "action", "targetId", "status", "reason")
            change = {k: record[k] for k in fields if k in record}
            self.enqueue(Publication(self.generation, [{"kind": "action", **change}]))

        if message.admission:
            message.admission.set_result(None)

    def blocked_reason(self, record: dict) -> str | None:
        if not self.book or self.loading:
            return "Account is reconnecting."
        view = self.book.view
        if view["permission"] != "Trading":
            return "Trading permission required."
        if time.time_ns() // 1_000_000 - view["time"] >= 60000:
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
        self.book = Book(request.snapshot, self.confirmed, self.evidence)
        self.loading = True
        self.reader = asyncio.create_task(
            self.read(self.generation, self.book.cursor, self.book.session)
        )

    def reply_if_ready(self) -> None:
        if not self.book or self.loading or self.pending:
            return
        for request in self.waiting:
            if not request.reply.done():
                request.reply.set_result(deepcopy(self.book.view))
        self.waiting.clear()

    def reject_waiters(self) -> None:
        for request in self.waiting:
            if not request.reply.done():
                request.reply.set_exception(ContinuityError())
        self.waiting.clear()

    def stop_reader(self) -> None:
        self.generation += 1
        if self.reader:
            self.reader.cancel()

    def invalidate(self) -> None:
        self.stop_reader()
        if self.book and self.loading:
            self.book.discard_disputed_rows()
        self.book = None
        self.pending.clear()
        self.enqueue(Publication(self.generation, [{"kind": "reset"}], invalidate=True))
        self.reject_waiters()

    async def read(self, generation: int, cursor: str, session: str) -> None:
        try:
            buffered = cast(Batch, await self.broker.xrange(self.source, min=cursor, count=1026))
            if not buffered or buffered[0][0] != cursor or len(buffered) > 1025:
                raise ContinuityError
            if await self.broker.get(self.source + ":session") != session:
                raise ContinuityError
            await self.inbox.put(Delivery(generation, buffered[1:]))
            cursor = buffered[-1][0]
            while True:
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
                await self.inbox.put(Delivery(generation, batch))
        except Exception as exc:
            await self.inbox.put(Delivery(generation, exc))

    def deliver(self, book: Book, batch: Batch | Exception) -> None:
        if isinstance(batch, Exception):
            raise batch
        # A disputed row invalidates readiness, but cannot invalidate confirmed deals.
        self.confirmed = book.deals
        changes = []
        for _, fact in batch:
            change = book.apply(fact)
            if change:
                changes.append(change)
        if self.loading:
            book.check_reconciliation()
            self.loading = False
            changes = [{"kind": "reset"}]
        self.enqueue(Publication(self.generation, changes))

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
            if not publication.invalidate and publication.generation == self.generation:
                await self.workspace.set(self.target + ":ready", "1", ex=8)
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
                self.reconciled_at = self.book.view["time"]
        if self.pending:
            self.publisher = asyncio.create_task(self.publish(self.pending[0]))

    async def close(self):
        tasks = [task for task in (self.writer, self.reader, self.publisher) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.reject_waiters()


class Supervisor:
    def __init__(self, broker: Redis, workspace: Redis, limit: int = 1000):
        self.runtimes: dict[str, Runtime] = {}
        self.broker = broker
        self.workspace = workspace
        self.limit = limit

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

    async def join(self, snapshot: dict, refresh: bool = False) -> dict:
        route = f"{snapshot['environment']}:{snapshot['accountId']}"
        if route not in self.runtimes:
            self.runtimes[route] = Runtime(self.broker, self.workspace, route, self.limit)
        runtime = self.runtimes[route]
        request = Join(snapshot, asyncio.get_running_loop().create_future(), refresh)
        async with asyncio.timeout(12):
            await runtime.inbox.put(request)
            return await request.reply

    async def close(self):
        await asyncio.gather(*(runtime.close() for runtime in self.runtimes.values()))
        await self.broker.aclose()
        await self.workspace.aclose()
