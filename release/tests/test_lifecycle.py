"""Upgrade admission, backup ordering and failure containment."""

import io
import json
import secrets
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from release.installer.configuration import render_configuration
from release.installer.lifecycle import ADMISSION_SERVICES, APPLICATION_SERVICES, Lifecycle
from release.installer.model import InstallationError, Locations, Release, write_json
from release.tests.test_model import manifest
from scripts import generate_env


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.locations = Locations(root / "config", root / "data", root / "state", root / "bundle")
        self.record = {
            "schema_version": 1,
            "project": "algotrader-123456abcdef",
            "version": "v1.0.0",
            "ui_port": 8088,
            "stopped": False,
        }
        write_json(self.locations.record, self.record)
        write_json(self.locations.release_dir("v1.0.0") / "release.json", manifest())
        self.docker = Mock()
        self.docker.sql.return_value = "f"
        self.lifecycle = Lifecycle(self.locations, self.docker)
        target = manifest("v1.1.0-alpha.1")
        self.target = Release(target["version"], target["images"], 18)
        self.prepare = patch("release.installer.lifecycle.prepare_release").start()
        self.render = patch("release.installer.lifecycle.render_configuration").start()
        self.addCleanup(patch.stopall)

    def test_add_account_updates_all_market_routes_before_verification(self):
        with (
            patch("release.installer.lifecycle.require_callback_port"),
            patch("release.installer.lifecycle.authorize", return_value="23"),
            patch.object(self.lifecycle, "check_account"),
        ):
            self.lifecycle.add_account()
        services = self.docker.compose.call_args.args[1]
        for service in (
            "broker-service",
            "database-accessor-api",
            "ingestion-service",
            "indicator-api",
            "realtime-service",
        ):
            self.assertIn(service, services)

    def test_busy_backtests_do_not_stop_worker_or_take_backup(self):
        self.docker.sql.return_value = "t"
        with patch.object(self.lifecycle, "backup") as backup:
            with self.assertRaisesRegex(InstallationError, "queued/running"):
                self.lifecycle.upgrade(self.target)
        backup.assert_not_called()
        self.render.assert_not_called()
        commands = [call.args[1] for call in self.docker.compose.call_args_list]
        self.assertIn(["stop", "--timeout", "60", "frontend", "backtester-api"], commands)
        self.assertFalse(
            any("backtester-worker" in args and args[0] == "stop" for args in commands)
        )
        self.assertNotIn("pending_upgrade", self.locations.installed())

    def test_backup_failure_does_not_apply_new_config_or_migrations(self):
        with patch.object(self.lifecycle, "backup", side_effect=InstallationError("disk full")):
            with self.assertRaisesRegex(InstallationError, "disk full"):
                self.lifecycle.upgrade(self.target)
        self.render.assert_not_called()
        self.assertNotIn("pending_upgrade", self.locations.installed())
        commands = [call.args[1] for call in self.docker.compose.call_args_list]
        self.assertFalse(any("--in-container" in args for args in commands))
        self.assertEqual(commands[-1][0], "up")

    def test_migration_failure_leaves_writers_stopped_and_recovery_marker(self):
        def compose(record, args, **kwargs):
            if "--in-container" in args:
                raise InstallationError("migration rejected")
            return ""

        self.docker.compose.side_effect = compose
        with patch.object(
            self.lifecycle, "backup", return_value=self.locations.state / "backups/one"
        ):
            with self.assertRaisesRegex(InstallationError, "migration rejected"):
                self.lifecycle.upgrade(self.target)
        saved = self.locations.installed()
        self.assertEqual(saved["version"], "v1.0.0")
        self.assertEqual(saved["pending_upgrade"]["version"], self.target.version)
        with self.assertRaisesRegex(InstallationError, "RECOVERY"):
            self.lifecycle.start()
        commands = [call.args[1] for call in self.docker.compose.call_args_list]
        self.assertIn(["stop", "--timeout", "60", *APPLICATION_SERVICES, "redis"], commands)
        self.assertFalse(any(args[0] == "up" and "--wait-timeout" in args for args in commands))

    def test_success_changes_version_only_after_migration_and_readiness(self):
        observed = []

        def ready(record, **kwargs):
            observed.append(self.locations.installed()["version"])

        with (
            patch.object(
                self.lifecycle, "backup", return_value=self.locations.state / "backups/one"
            ),
            patch.object(self.lifecycle, "check_ready", side_effect=ready),
        ):
            self.lifecycle.upgrade(self.target)
        self.assertEqual(observed, ["v1.0.0"])
        self.assertEqual(self.locations.installed()["version"], self.target.version)
        self.assertNotIn("pending_upgrade", self.locations.installed())
        self.assertEqual(self.locations.installed()["ui_port"], 8088)
        self.assertEqual(self.locations.installed()["project"], self.record["project"])

    def test_upgrade_from_release_without_live_trading(self):
        old = manifest()
        old["images"].pop("live-trading-service")
        write_json(self.locations.release_dir("v1.0.0") / "release.json", old)
        with (
            patch.object(self.lifecycle, "backup", return_value=self.locations.state / "backup"),
            patch.object(self.lifecycle, "check_ready"),
        ):
            self.lifecycle.upgrade(self.target)
        for call in self.docker.compose.call_args_list:
            record, args = call.args
            if record["version"] == "v1.0.0":
                self.assertNotIn("live-trading-service", args)
        self.assertEqual(self.locations.installed()["version"], self.target.version)

    def test_downgrade_is_rejected_before_docker_mutation(self):
        old = manifest("v0.9.0")
        with self.assertRaisesRegex(InstallationError, "newer"):
            self.lifecycle.upgrade(Release(old["version"], old["images"], 18))
        self.docker.pull.assert_not_called()
        self.docker.compose.assert_not_called()

    def test_failed_and_cancelled_reconnect_keep_original_account_online(self):
        self.record.update(account_id="12", environment="demo")
        write_json(self.locations.record, self.record)
        self.locations.config.mkdir()
        topology = self.locations.release_dir("v1.0.0") / "topology.yaml"
        topology.write_bytes(generate_env.TOPOLOGY_PATH.read_bytes())
        values = {key: secrets.token_hex() for key in generate_env.REQUIRED_SECRETS}
        values.update(
            ACCOUNT_ID="12",
            CTRADER_HOST_TYPE="demo",
            CTRADER_ADDITIONAL_ACCOUNTS=json.dumps({"23": {"CTRADER_HOST_TYPE": "demo"}}),
        )
        source = self.locations.config / ".env.secrets.local"
        source.write_text(generate_env.format_env(values))
        self.render.side_effect = render_configuration
        online = {"12", "23"}

        def compose(record, args, **kwargs):
            if args[0] == "stop" and "broker-service" in args:
                online.clear()
            if args[0] == "up" and ("broker-service" in args or "360" in args):
                broker = generate_env.read_env(self.locations.config / ".env.secrets.broker")
                online.update({"12", "23"})
                online.difference_update(broker.get("BROKER_PENDING_RECONNECTS", "").split(","))
            if args[0] == "exec":
                self.assertIn("12", online)
                return json.dumps({"account_id": "12", "environment": "demo"})

        self.docker.compose.side_effect = compose
        with (
            patch("release.installer.lifecycle.choose", return_value="23"),
            patch("release.installer.lifecycle.authorize") as authorize,
        ):
            for error in (KeyboardInterrupt(), InstallationError("Redis unavailable")):
                authorize.side_effect = error
                with self.assertRaises(type(error)):
                    self.lifecycle.reconnect()
                self.assertEqual(online, {"12"})
                self.lifecycle.check_ready(self.lifecycle.current())
                self.lifecycle.start()
                self.assertEqual(online, {"12"})
            authorize.side_effect = None
            with patch.object(self.lifecycle, "check_account") as check:
                self.lifecycle.reconnect()
                check.assert_called_once_with("23")
            self.assertEqual(online, {"12", "23"})

    def test_failed_reconnect_never_restarts_broker_or_promotes_configuration(self):
        with patch(
            "release.installer.lifecycle.authorize",
            side_effect=InstallationError("Redis unavailable"),
        ):
            with self.assertRaisesRegex(InstallationError, "Redis unavailable"):
                self.lifecycle.reconnect()
        self.render.assert_not_called()
        self.assertTrue(self.locations.installed()["pending_reconnect"])
        commands = [call.args[1] for call in self.docker.compose.call_args_list]
        self.assertFalse(any(args[0] == "up" and "broker-service" in args for args in commands))
        with self.assertRaisesRegex(InstallationError, "reconnect again"):
            self.lifecycle.start()

    def test_admission_stays_closed_until_candidate_is_durably_accepted(self):
        observed = []

        def compose(record, args, **kwargs):
            if args[0] == "up" and any(service in args for service in ADMISSION_SERVICES):
                observed.append(self.locations.installed()["version"])
            return ""

        self.docker.compose.side_effect = compose
        with (
            patch.object(
                self.lifecycle, "backup", return_value=self.locations.state / "backups/one"
            ),
            patch.object(self.lifecycle, "check_ready"),
        ):
            self.lifecycle.upgrade(self.target)
        self.assertEqual(observed, [self.target.version])

    def test_failure_after_admission_never_stops_a_newly_active_worker(self):
        def compose(record, args, **kwargs):
            if args[0] == "up" and "frontend" in args:
                raise InstallationError("frontend startup failed after new work was accepted")
            return ""

        self.docker.compose.side_effect = compose
        with (
            patch.object(
                self.lifecycle, "backup", return_value=self.locations.state / "backups/one"
            ),
            patch.object(self.lifecycle, "check_ready"),
        ):
            with self.assertRaisesRegex(InstallationError, "frontend startup"):
                self.lifecycle.upgrade(self.target)
        self.assertEqual(self.locations.installed()["version"], self.target.version)
        last_command = self.docker.compose.call_args_list[-1].args[1]
        self.assertEqual(last_command[0], "up")

    def test_callback_conflict_does_not_stop_broker_or_mark_reconnect_pending(self):
        self.docker.run.side_effect = InstallationError("port is already allocated")
        with patch("release.installer.lifecycle.authorize") as authorize:
            with self.assertRaisesRegex(InstallationError, "Cannot reserve localhost:8080"):
                self.lifecycle.reconnect()
        authorize.assert_not_called()
        self.docker.compose.assert_not_called()
        self.assertNotIn("pending_reconnect", self.locations.installed())

    def test_start_and_reconnect_preserve_saved_ui_and_storage_identity(self):
        self.record.update(account_id="123", environment="demo")
        write_json(self.locations.record, self.record)
        with (
            patch.object(self.lifecycle, "check_ready"),
            patch("release.installer.lifecycle.authorize"),
        ):
            self.lifecycle.start()
            self.lifecycle.reconnect()
        saved = self.locations.installed()
        self.assertEqual(saved["ui_port"], 8088)
        self.assertEqual(saved["project"], self.record["project"])

    def test_recovery_guide_is_embedded_without_readme_heading_dependencies(self):
        folder = self.locations.state / "recovery"
        folder.mkdir()
        self.lifecycle.write_recovery(
            folder,
            self.record,
            self.target,
            {"POSTGRES_DB": "finance_data", "POSTGRES_USER": "postgres"},
        )
        instructions = (folder / "RECOVERY.md").read_text()
        self.assertIn("timescaledb_pre_restore", instructions)
        self.assertIn("timescaledb_post_restore", instructions)
        self.assertIn("algotrader-123456abcdef", instructions)

    def test_setup_checks_callback_before_credentials_or_installation_record(self):
        self.locations.record.unlink()
        self.docker.run.side_effect = ["", InstallationError("address already in use")]
        with patch("release.installer.lifecycle.authorize") as authorize:
            with self.assertRaisesRegex(InstallationError, "localhost:8080"):
                self.lifecycle.setup(self.target)
        authorize.assert_not_called()
        self.assertFalse(self.locations.record.exists())
        self.docker.compose.assert_not_called()

    def test_optional_referral_is_visible_before_fresh_broker_authorization(self):
        self.locations.record.unlink()
        output = io.StringIO()
        link = "https://www.ictrading.com?camp=86158"

        def authorize(*args):
            self.assertEqual(output.getvalue().count(link), 1)
            self.assertIn("Optional broker signup", output.getvalue())
            self.assertIn("may earn a commission", output.getvalue())
            self.locations.config.mkdir()
            (self.locations.config / ".env.secrets.local").write_text(
                "ACCOUNT_ID=123\nCTRADER_HOST_TYPE=demo\n"
            )

        with (
            redirect_stdout(output),
            patch("release.installer.lifecycle.authorize", side_effect=authorize),
            patch.object(self.lifecycle, "check_ready"),
        ):
            self.lifecycle.setup(self.target)
            self.assertEqual(output.getvalue().count(link), 1)
            output.seek(0)
            output.truncate()
            self.lifecycle.start()
            with self.assertRaisesRegex(InstallationError, "already exists"):
                self.lifecycle.setup(self.target)
            self.assertNotIn(link, output.getvalue())
