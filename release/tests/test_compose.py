"""Release topology boundaries independent of local developer configuration."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class ReleaseComposeTests(unittest.TestCase):
    def test_only_the_frontend_is_exposed_on_loopback(self):
        services = yaml.safe_load((ROOT / "release/compose.yaml").read_text())["services"]
        for name, service in services.items():
            self.assertNotIn("build", service)
            self.assertNotIn("container_name", service)
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertNotIn("/var/run/docker.sock", str(service))
            if name == "frontend":
                self.assertEqual(service["ports"], ["127.0.0.1:${ALGOTRADER_UI_PORT:-8000}:8080"])
            else:
                self.assertNotIn("ports", service)
            for env_file in service.get("env_file", []):
                self.assertEqual(env_file["format"], "raw")

    def test_packaged_proxy_targets_match_managed_internal_ports(self):
        nginx = (ROOT / "release/nginx.conf").read_text()
        for host in (
            "database-accessor-api",
            "backtester-api",
            "indicator-api",
            "live-trading-service",
            "broker-service",
            "ingestion-service",
            "realtime-service",
        ):
            self.assertIn(f"http://{host}:8080", nginx)
        compose = yaml.safe_load((ROOT / "release/compose.yaml").read_text())
        self.assertIn(
            "REALTIME_SERVICE_HEALTH_PORT:-8081",
            str(compose["services"]["realtime-service"]["healthcheck"]),
        )

    def test_broker_proxy_allows_only_exact_connection_paths(self):
        nginx = (ROOT / "release/nginx.conf").read_text()
        broker_route = next(
            line.split()[2] for line in nginx.splitlines() if "location ~ ^/api/broker/" in line
        )
        for path in ("connection", "connections"):
            self.assertRegex(f"/api/broker/{path}", broker_route)
        for path in ("connections/", "connections/123", "connectionss", "accounts/actions"):
            self.assertNotRegex(f"/api/broker/{path}", broker_route)

    def test_only_reload_can_change_the_shared_strategy_archive(self):
        services = yaml.safe_load((ROOT / "release/compose.yaml").read_text())["services"]
        writer = services["backtester-api"]
        archive = writer["environment"]["STRATEGY_ARCHIVE_DIR"]
        mount = next(v for v in writer["volumes"] if v["target"] == archive)
        self.assertFalse(mount["read_only"])
        for name in ("backtester-worker", "live-trading-service"):
            reader = services[name]
            self.assertEqual(reader["environment"]["STRATEGY_ARCHIVE_DIR"], archive)
            self.assertNotIn("STRATEGY_PRIVATE_DIR", reader["environment"])
            self.assertEqual(reader["volumes"], [{**mount, "read_only": True}])

    def test_persistent_state_is_independent_of_release_files(self):
        compose = yaml.safe_load((ROOT / "release/compose.yaml").read_text())
        self.assertEqual(set(compose["volumes"]), {"timescaledb_data", "redis_data"})
        self.assertIn("-h 127.0.0.1", compose["services"]["timescaledb"]["healthcheck"]["test"][1])
        self.assertEqual(
            compose["services"]["timescaledb"]["volumes"], ["timescaledb_data:/var/lib/postgresql"]
        )
        self.assertEqual(compose["services"]["redis"]["volumes"], ["redis_data:/data"])


if __name__ == "__main__":
    unittest.main()
