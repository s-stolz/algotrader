import json
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from live_trading.accounts.manual_actions import Intent, ManualActions
from live_trading.accounts.workspace import Supervisor


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.supervisor = AsyncMock(spec=Supervisor)
        self.supervisor.admit_action.return_value = None
        self.actions = ManualActions(
            "http://broker", "http://db", httpx.MockTransport(self.handle), self.supervisor
        )
        self.submissions = []
        self.reply = httpx.Response(200, json=dict(status="pending", orderId="5"))

    def handle(self, request):
        body = json.loads(request.content)
        if request.url.path == "/manual-actions":
            self.record = dict(body, status="pending")
            return httpx.Response(201, json=self.record)
        if request.method == "PATCH":
            self.record.update(body)
            return httpx.Response(200, json=self.record)
        if request.url.path == "/accounts/actions/readback":
            status = "confirmed" if body.get("orderId") == "5" else "unknown"
            return httpx.Response(200, json=dict(status=status))
        if body["action"] == "cancel":
            self.assertEqual(self.record["orderId"], body["targetId"])
        self.submissions.append(body)
        return self.reply

    async def close_position(self):
        return await self.actions.submit(
            Intent.model_validate(
                dict(
                    commandId=str(uuid4()),
                    environment="demo",
                    accountId="42",
                    instrumentId="7",
                    targetId="6",
                    action="close",
                    side="BUY",
                    remaining="2.50",
                    quantity="1.25",
                )
            )
        )

    async def test_admission_timeout_releases_unsent_close(self):
        self.supervisor.admit_action.side_effect = [TimeoutError, None]
        await self.close_position()
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.record["status"], "rejected")
        self.assertIn("timed out", self.record["reason"])
        self.assertEqual((await self.close_position())["status"], "confirmed")

    async def test_only_explicit_non_dispatch_releases_an_unavailable_close(self):
        for headers, status in [({}, "unknown"), ({"X-Broker-Dispatch": "not-sent"}, "rejected")]:
            self.reply = httpx.Response(
                503, headers=headers, json={"detail": "Broker account unavailable"}
            )
            await self.close_position()
            self.assertEqual(self.record["status"], status)
        self.assertEqual(self.record["reason"], "Broker account unavailable")

    async def test_cancellation_binds_verified_target_before_dispatch(self):
        intent = Intent.model_validate(
            dict(
                commandId=str(uuid4()),
                environment="demo",
                accountId="42",
                instrumentId="7",
                targetId="5",
                action="cancel",
                side="BUY",
                remaining="0.05",
                quantity=None,
            )
        )
        result = await self.actions.submit(intent)
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(len(self.submissions), 1)
