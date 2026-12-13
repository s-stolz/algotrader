import asyncio
import time
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from live_trading.accounts.workspace import Book, Evidence, Supervisor


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_actions_depend_on_account_continuity_when_valuation_is_old(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"
        redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})]
        lost = asyncio.Event()
        disconnected = asyncio.Event()
        redis.delete.side_effect = lambda key: disconnected.set()

        async def read(streams, **kwargs):
            if "account-events:v1:demo:42" in streams:
                await lost.wait()
                return []
            await asyncio.Future()

        redis.xread.side_effect = read
        now = time.time_ns() // 1_000_000
        redis.xrevrange.side_effect = lambda key, count: (
            [("11-0", dict(b="100", a="101", t=str(now)))] if key.endswith(":7") else []
        )
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        row = dict(id="5", instrumentId="7", side="BUY", quantity="1", price="100")
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={"7": "BTCUSD"},
            permission="Trading",
            time=now - 61000,
            positions=[],
            orders=[row],
            deals=[],
            balance="100",
            equity="100",
            usedMargin="0",
            freeMargin="100",
            unrealized="0",
            currency="EUR",
            valuation=dict(routes={"7": ["-8"]}, digits=2, costs="0"),
        )
        await supervisor.join(dict(snapshot, valuation=dict(routes={}, digits=2, costs="0")))
        cancel = dict(
            environment="demo",
            accountId="42",
            commandId="cancel",
            action="cancel",
            targetId="5",
            instrumentId="7",
            side="BUY",
            remaining="1",
        )
        self.assertIsNone(await supervisor.admit_action(cancel))

        await supervisor.join(dict(snapshot, positions=[dict(row, id="6")]), refresh=True)
        self.assertTrue(supervisor.valuation("demo", "42")["stale"])
        close = dict(cancel, commandId="close", action="close", targetId="6", quantity="0.5")
        reason = await supervisor.admit_action(dict(close, remaining="2"))
        self.assertIn("row changed", reason or "")
        self.assertIsNone(await supervisor.admit_action(close))

        with patch("live_trading.accounts.workspace.time") as clock:
            clock.monotonic.return_value = time.monotonic() + 10
            self.assertEqual(
                await supervisor.admit_action(cancel), "Refresh the account before trading."
            )
        redis.get.return_value = None
        lost.set()
        await asyncio.wait_for(disconnected.wait(), 1)
        self.assertEqual(await supervisor.admit_action(cancel), "Account is reconnecting.")

    async def test_release_idle_readers_after_view_and_pending_action_end(self):
        redis = AsyncMock()
        viewed = {"workspace:v1:live:23:viewed", "workspace:v1:demo:42:viewed"}
        redis.get.side_effect = lambda key: (
            "broker" if key.endswith(":session") else ("1" if key in viewed else None)
        )
        redis.xadd.return_value = "20-0"
        redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})]
        released = asyncio.Queue()

        async def read(streams, **kwargs):
            try:
                await asyncio.Future()
            finally:
                released.put_nowait(next(iter(streams)))

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis, idle_seconds=0.03)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={"7": "BTCUSD"},
            time=100,
            positions=[],
            orders=[],
            deals=[],
        )
        await supervisor.join(snapshot)
        await supervisor.join(dict(snapshot, environment="live", accountId="23"))
        action = dict(
            environment="demo",
            accountId="42",
            commandId="intent",
            action="cancel",
            targetId="5",
            status="unknown",
        )
        await supervisor.report_action(action)
        viewed.remove("workspace:v1:demo:42:viewed")
        await asyncio.sleep(0.1)
        self.assertTrue(released.empty())
        await supervisor.report_action(dict(action, status="confirmed"))
        self.assertEqual(await asyncio.wait_for(released.get(), 1), "account-events:v1:demo:42")
        self.assertEqual(supervisor.history_boundary("live", "23"), 100)
        viewed.clear()
        self.assertEqual(await asyncio.wait_for(released.get(), 1), "account-events:v1:live:23")
        self.assertIsNone(supervisor.history_boundary("live", "23"))

    def test_corrected_history_keeps_only_streamed_partial_cancellation(self):
        evidence = Evidence()
        snapshot = dict(
            cursor="10-0",
            session="broker",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
            orderHistory=[dict(id="10", status="filled", executedQuantity="0.05")],
        )
        book = Book(snapshot, {}, evidence)
        book.apply(
            dict(
                kind="removeOrder", id="10", time="101", status="cancelled", executedQuantity="0.02"
            )
        )
        self.assertEqual(book.order_outcomes["10"], "filled")
        self.assertEqual(book.executed_orders["10"], Decimal("0.05"))

        corrected = Book(dict(snapshot, orderHistory=[]), {}, evidence)
        self.assertEqual(corrected.order_outcomes["10"], "cancelled")
        self.assertEqual(corrected.executed_orders["10"], Decimal("0.02"))

    async def test_flat_account_needs_currency_even_without_quote_streams(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"
        redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})]

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
            balance="100",
            equity="100",
            usedMargin="0",
            freeMargin="100",
            unrealized="0",
            currency=None,
            valuation=dict(routes={}, digits=2, costs="0"),
        )
        view = await supervisor.join(snapshot)
        self.assertTrue(view["stale"])
        self.assertTrue(supervisor.valuation("demo", "42")["stale"])
        restored = await supervisor.join(dict(snapshot, currency="USD"))
        self.assertEqual(restored["currency"], "USD")
        self.assertFalse(restored["stale"])
        self.assertFalse(supervisor.valuation("demo", "42")["stale"])

    async def test_join_buffers_external_fill_and_recovery_retains_deal_once(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.side_effect = ["20-0", "20-1", "20-2", "20-3", "20-4"]
        fill = dict(
            kind="deal",
            id="4",
            orderId="5",
            positionId="6",
            instrumentId="7",
            side="BUY",
            quantity="1.23",
            price="101.2",
            time="1750000000000",
        )
        old = dict(fill, kind="order", id="5", time="1749999999999")
        redis.xrange.return_value = [
            ("10-0", {"kind": "checkpoint"}),
            ("10-1", fill),
            ("10-2", fill),
            ("10-3", old),
        ]
        arrived = asyncio.Event()

        async def read(*args, **kwargs):
            arrived.set()
            await asyncio.Future()

        redis.xread.side_effect = read
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={"7": "BTCUSD"},
            time=1749999990000,
            positions=[],
            orders=[],
            deals=[],
        )
        supervisor = Supervisor(redis, redis, limit=17)
        self.addAsyncCleanup(supervisor.close)
        view = await supervisor.join(snapshot)
        self.assertEqual(view["cursor"], "20-0")
        self.assertEqual([d["symbol"] for d in view["deals"]], ["BTCUSD"])
        self.assertEqual(view["orders"], [])
        self.assertNotIn("session", view)
        self.assertNotIn("symbols", view)
        await asyncio.wait_for(arrived.wait(), 1)
        key = "workspace:v1:demo:42"
        redis.xadd.assert_awaited_once_with(key, {"kind": "reset"}, maxlen=17, approximate=True)
        snapshot.update(cursor="10-4", deals=view["deals"])
        redis.xrange.return_value = [("10-4", {"kind": "checkpoint"}), ("10-5", fill)]
        recovered = await supervisor.join(snapshot, refresh=True)
        self.assertEqual(len(recovered["deals"]), 1)
        redis.xrange.return_value = [("10-6", {"kind": "checkpoint"})]
        late = await supervisor.join(dict(snapshot, cursor="10-6", deals=[]), refresh=True)
        self.assertEqual([row["id"] for row in late["deals"]], ["4"])

    async def test_terminal_rows_cannot_return_on_equal_time_or_lagging_refresh(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
        )
        order = dict(kind="order", id="5", time="120", instrumentId="7", side="BUY", quantity="2")
        position = dict(order, kind="position", id="6")
        fill = dict(order, kind="deal", id="8", orderId="5", positionId="6")
        facts = [
            dict(order, time="110"),
            fill,
            dict(kind="removeOrder", id="5", time="120"),
            dict(kind="removePosition", id="6", time="120"),
            order,
            position,
            dict(fill, id="9", orderId="10", positionId="11"),
            dict(order, id="10", quantity="1"),
        ]
        redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})] + [
            (f"10-{i}", fact) for i, fact in enumerate(facts, 1)
        ]
        view = await supervisor.join(snapshot)
        self.assertEqual([(r["id"], r["quantity"]) for r in view["orders"]], [("10", "1")])
        self.assertEqual(view["positions"], [])
        redis.xrange.return_value = [("11-0", {"kind": "checkpoint"})]
        snapshot.update(cursor="11-0", time=130, orders=view["orders"])
        for collection, row in (("orders", order), ("positions", position)):
            with self.assertRaises(RuntimeError):
                await supervisor.join(dict(snapshot, **{collection: [row]}), refresh=True)
            redis.delete.assert_awaited_with("workspace:v1:demo:42:ready")
        recovered = await supervisor.join(snapshot, refresh=True)
        self.assertEqual(recovered["orders"], view["orders"])
        self.assertEqual(len(recovered["deals"]), 2)

        # A new partial fill permits another row in the same millisecond. A conflicting
        # row without another fill needs a broker read before the view is ready.
        remaining = dict(order, id="10", time="140", quantity="0.5")
        redis.xrange.return_value = [
            ("11-0", {"kind": "checkpoint"}),
            ("11-1", dict(order, id="10", time="140", quantity="1")),
            (
                "11-2",
                dict(fill, id="12", orderId="10", positionId="11", time="140", quantity="0.5"),
            ),
            ("11-3", remaining),
            ("11-4", dict(remaining, quantity="1")),
        ]
        with self.assertRaises(RuntimeError):
            await supervisor.join(snapshot, refresh=True)
        redis.xrange.return_value = [("12-0", {"kind": "checkpoint"})]
        verified = await supervisor.join(
            dict(snapshot, time=150, cursor="12-0", orders=[remaining]), refresh=True
        )
        self.assertEqual(verified["orders"][0]["quantity"], "0.5")
        self.assertEqual({row["id"] for row in verified["deals"]}, {"8", "9", "12"})

    async def test_buffered_exposure_must_agree_with_the_same_broker_version(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        fill = dict(
            kind="deal",
            id="4",
            orderId="5",
            positionId="6",
            instrumentId="7",
            side="BUY",
            quantity="1",
            time="120",
        )
        for kind, identity in (("order", "5"), ("position", "6")):
            with self.subTest(kind=kind):
                collection = kind + "s"
                row = dict(id=identity, instrumentId="7", side="BUY", quantity="1", time=90)
                snapshot = dict(
                    cursor="10-0",
                    session="broker",
                    environment="demo",
                    accountId=identity,
                    symbols={},
                    time=100,
                    positions=[],
                    orders=[],
                    deals=[],
                )
                snapshot[collection] = [row]
                snapshot[kind + "Updates"] = {identity: 120}
                late = dict(row, kind=kind, quantity="2", time="120")
                redis.xrange.return_value = [
                    ("10-0", {"kind": "checkpoint"}),
                    ("10-1", fill),
                    ("10-2", late),
                ]
                with self.assertRaises(RuntimeError):
                    await supervisor.join(snapshot)
                redis.delete.assert_awaited_with(f"workspace:v1:demo:{identity}:ready")

                redis.xrange.return_value = [("11-0", {"kind": "checkpoint"})]
                snapshot.update(cursor="11-0", time=130, deals=[dict(fill, time=120)])
                recovered = await supervisor.join(snapshot, refresh=True)
                self.assertEqual(recovered[collection], [row])
                self.assertEqual([deal["id"] for deal in recovered["deals"]], ["4"])

    async def test_refetch_resolves_conflicting_events_even_when_replay_aborts(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        order = dict(id="5", instrumentId="7", side="BUY", quantity="1", time=90)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[order],
            orderUpdates={"5": 120},
            deals=[],
        )
        fill = dict(order, kind="deal", id="4", orderId="5", positionId="6", time="120")
        remaining = dict(order, kind="order", time="120")
        redis.xrange.return_value = [
            ("10-0", {"kind": "checkpoint"}),
            ("10-1", fill),
            ("10-2", dict(remaining, quantity="2")),
            ("10-3", remaining),
        ]
        with self.assertRaises(RuntimeError):
            await supervisor.join(snapshot)
        redis.xrange.return_value = [("11-0", {"kind": "checkpoint"})]
        verified = await supervisor.join(dict(snapshot, cursor="11-0", time=130), refresh=True)
        self.assertEqual(verified["orders"], [order])
        self.assertEqual([row["id"] for row in verified["deals"]], ["4"])

    async def test_refresh_requires_complete_history_back_to_the_previous_snapshot(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"
        redis.xrange.return_value = [("10-0", {"kind": "checkpoint"})]

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            historyFrom=0,
            positions=[],
            orders=[],
            deals=[],
        )
        await supervisor.join(snapshot)
        for incomplete in (dict(moreDeals=True), dict(historyFrom=101), dict(time=99)):
            with self.assertRaises(RuntimeError):
                await supervisor.join({**snapshot, **incomplete}, refresh=True)
            redis.delete.assert_awaited_with("workspace:v1:demo:42:ready")
        complete = await supervisor.join(dict(snapshot, historyFrom=100, time=200), refresh=True)
        self.assertEqual(complete["time"], 200)
        self.assertNotIn("historyFrom", complete)

    async def test_blocked_join_and_lost_cursor_do_not_stop_another_account(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "2-0"
        blocked = asyncio.Event()
        release = asyncio.Event()

        async def replay(key, **kwargs):
            if key.endswith(":42"):
                blocked.set()
                await release.wait()
                return []
            return [("1-0", {"kind": "checkpoint"})]

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        redis.xrange.side_effect = replay
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="1-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
        )
        slow = asyncio.create_task(supervisor.join(snapshot))
        await asyncio.wait_for(blocked.wait(), 1)
        ready = await asyncio.wait_for(supervisor.join(dict(snapshot, accountId="43")), 1)
        self.assertEqual(ready["accountId"], "43")
        self.assertFalse(slow.done())
        release.set()
        with self.assertRaises(RuntimeError):
            await slow

    async def test_refresh_requires_current_order_and_position_after_partial_fill(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        redis.xadd.return_value = "20-0"

        async def read(*args, **kwargs):
            await asyncio.Future()

        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
        )
        order = dict(kind="order", id="5", time="120", instrumentId="7", side="BUY", quantity="1")
        position = dict(order, kind="position", id="6")
        redis.xrange.return_value = [
            ("10-0", {"kind": "checkpoint"}),
            ("10-1", dict(order, kind="deal", id="4", orderId="5", positionId="6")),
            ("10-2", order),
            ("10-3", position),
        ]
        view = await supervisor.join(snapshot)
        redis.xrange.return_value = [("11-0", {"kind": "checkpoint"})]
        snapshot.update(cursor="11-0", time=130, orders=view["orders"], positions=view["positions"])
        for collection in ("orders", "positions"):
            stale = dict(view[collection][0], quantity="2", time=90)
            with self.assertRaises(RuntimeError):
                await supervisor.join({**snapshot, collection: [stale]}, refresh=True)
            redis.delete.assert_awaited_with("workspace:v1:demo:42:ready")
        snapshot.update(
            orders=[dict(view["orders"][0], quantity="3", time=90)],
            positions=[dict(view["positions"][0], quantity="4", time=90)],
            orderUpdates={"5": 125},
            positionUpdates={"6": 126},
        )
        current = await supervisor.join(snapshot, refresh=True)
        self.assertEqual(current["orders"][0]["quantity"], "3")
        self.assertEqual(current["positions"][0]["quantity"], "4")
        self.assertEqual([row["id"] for row in current["deals"]], ["4"])
        self.assertNotIn("orderUpdates", current)

    async def test_slow_append_allows_same_account_recovery_but_gates_snapshot_cursor(self):
        redis = AsyncMock()
        redis.get.return_value = "broker"
        blocked = asyncio.Event()
        release = asyncio.Event()
        replaying = asyncio.Event()
        incoming = asyncio.Queue()
        writes = []

        async def append(key, fields, **kwargs):
            writes.append(fields["kind"])
            if fields["kind"] == "balance":
                blocked.set()
                await release.wait()
            return f"20-{len(writes)}"

        async def replay(key, min, **kwargs):
            if min == "12-0":
                replaying.set()
            return [(min, {"kind": "checkpoint"})]

        async def read(*args, **kwargs):
            return [("stream", await incoming.get())]

        redis.xadd.side_effect = append
        redis.xrange.side_effect = replay
        redis.xread.side_effect = read
        supervisor = Supervisor(redis, redis)
        self.addAsyncCleanup(supervisor.close)
        snapshot = dict(
            cursor="10-0",
            session="broker",
            environment="demo",
            accountId="42",
            symbols={},
            time=100,
            positions=[],
            orders=[],
            deals=[],
        )
        await supervisor.join(snapshot)
        fill = dict(
            kind="deal",
            id="4",
            orderId="5",
            positionId="6",
            time="120",
            instrumentId="7",
            side="BUY",
            quantity="1",
        )
        incoming.put_nowait(
            [
                ("10-1", dict(kind="balance", version="1", balance="42")),
                ("10-2", fill),
            ]
        )
        await asyncio.wait_for(blocked.wait(), 1)
        recovery = asyncio.create_task(
            supervisor.join(dict(snapshot, time=130, cursor="12-0"), refresh=True)
        )
        try:
            await asyncio.wait_for(replaying.wait(), 1)
            self.assertFalse(recovery.done())
            self.assertEqual(writes, ["reset", "balance"])
        finally:
            release.set()
        recovered = await asyncio.wait_for(recovery, 1)
        self.assertEqual([row["id"] for row in recovered["deals"]], ["4"])
        self.assertEqual(writes, ["reset", "balance", "deal", "reset"])
        self.assertEqual(recovered["cursor"], "20-4")
