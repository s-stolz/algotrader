from __future__ import annotations

import unittest

from app.api.routers import meta

from .fakes import FakeContainer


class MetaRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_outage_preserves_connected_environment(self) -> None:
        container = FakeContainer()
        container.ctrader_connections = {"demo": True, "live": False}
        response = await meta.health(container)
        self.assertEqual(response["components"]["ctrader"]["status"], "starting")
        self.assertEqual(response["ctrader_connections"], {"demo": True, "live": False})

    async def test_health_shape(self) -> None:
        response = await meta.health(FakeContainer())
        self.assertEqual(response["instance_id"], "test-broker-instance")
        self.assertIn("status", response)
        self.assertIn("components", response)
        self.assertIn("ctrader", response["components"])
        self.assertIn("tokenLifecycle", response["components"])


if __name__ == "__main__":
    unittest.main()
