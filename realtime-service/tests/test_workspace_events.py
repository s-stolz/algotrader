import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.workspace_events import WorkspaceBridge


class WorkspaceEventsTests(unittest.IsolatedAsyncioTestCase):
    async def test_switch_joins_only_the_selected_enrolled_workspace(self):
        redis = AsyncMock()
        redis.xread.side_effect = OSError()
        with patch.dict("os.environ", {"BROKER_ADDITIONAL_ROUTES": '{"23":"live"}'}):
            bridge = WorkspaceBridge(redis, "demo", "42")
            self.addAsyncCleanup(bridge.close)
            socket = AsyncMock()
            route = dict(cursor="1-0", subscription="a", environment="demo", accountId="42")
            bridge.subscribe(socket, route)
            bridge.subscribe(
                socket, dict(route, subscription="b", environment="live", accountId="23")
            )
            await asyncio.sleep(0)
            redis.set.assert_awaited_once_with("workspace:v1:live:23:viewed", "1", ex=15)
            self.assertEqual(redis.xread.await_args.args[0], {"workspace:v1:live:23": "1-0"})
            self.assertEqual(json.loads(socket.send.await_args.args[0])["subscription"], "b")

    async def test_open_socket_requires_rejoin_on_redis_gap_or_overflow(self):
        for fault in ("disconnect", "trim", "overflow", "reset"):
            with self.subTest(fault=fault):
                redis = AsyncMock()
                redis.get.return_value = "1"
                redis.xrange.return_value = [("1-0", {"kind": "reset"})]
                rows = [("2-0", {"kind": "removeOrder", "id": "5"})]
                key = "workspace:v1:demo:42"
                redis.xread.side_effect = [
                    [(key, rows)],
                    {
                        "disconnect": OSError(),
                        "trim": [],
                        "overflow": [(key, rows * 129)],
                        "reset": [(key, [("3-0", {"kind": "reset"})])],
                    }[fault],
                ]
                bridge = WorkspaceBridge(redis, "demo", "42")
                self.addAsyncCleanup(bridge.close)
                socket = AsyncMock()
                received = []
                stopped = asyncio.Event()

                async def send(payload):
                    received.append(json.loads(payload))
                    if received[-1]["kind"] == "removeOrder" and fault == "trim":
                        redis.xrange.return_value = []
                    if received[-1]["kind"] in {"gap", "reset"}:
                        stopped.set()

                socket.send.side_effect = send
                bridge.subscribe(
                    socket,
                    dict(subscription="abc", cursor="1-0", environment="demo", accountId="42"),
                )
                await asyncio.wait_for(stopped.wait(), 1)
                self.assertEqual(received[-1]["kind"], "reset" if fault == "reset" else "gap")
                self.assertEqual([m["id"] for m in received if "id" in m], ["5"])
                self.assertTrue(all(m["subscription"] == "abc" for m in received))
                socket.close.assert_not_awaited()
                with self.assertRaises(ValueError):
                    bridge.subscribe(
                        socket,
                        dict(subscription="x", cursor="1-0", environment="live", accountId="42"),
                    )
