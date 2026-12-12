import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from adapters.source_archive import reload_sources
from adapters.strategy_catalog import (
    current_strategy,
    reload_private_strategies,
    resolve_strategy,
    resolve_submitted_strategy,
    strategy_catalog,
)
from domain.types import StrategyConfig
from strategies.registry import StrategyVersionUnavailableError

EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "libs/strategy_engine/src/strategies/examples/sma_crossover.py"
)


class TestPrivateStrategyReload(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = root / "strategies"
        self.folder.mkdir()
        self.enterContext(
            patch.dict(
                os.environ,
                {"STRATEGY_PRIVATE_DIR": str(self.folder), "STRATEGY_ARCHIVE_DIR": str(root)},
            )
        )
        self.original = EXAMPLE.read_text().replace('"sma_crossover"', '"my_sma"')
        self.file = self.folder / "local.py"
        self.file.write_text(self.original)

    def test_edits_failures_deletion_and_pinned_execution(self):
        self.assertFalse(any(item["strategy_id"] == "my_sma" for item in strategy_catalog()))
        self.assertEqual([], reload_private_strategies())
        version_one = StrategyConfig("my_sma", {}, 1)
        before = resolve_strategy(version_one)
        self.file.write_text(self.original.replace("] = 20,", "] = 30,"))
        self.assertEqual(1, current_strategy("my_sma").strategy_version)
        (self.folder / "broken.py").write_text("def invalid(")
        self.assertIn("broken.py:1:", reload_private_strategies()[0])
        self.assertEqual(2, current_strategy("my_sma").strategy_version)
        with self.assertRaises(StrategyVersionUnavailableError):
            resolve_strategy(version_one)
        latest = resolve_strategy(StrategyConfig("my_sma", {}, 2))
        self.assertEqual(30, latest.metadata["warmup_bars"])
        self.file.write_text("invalid(")
        self.assertEqual(2, len(reload_private_strategies()))
        self.assertEqual(2, current_strategy("my_sma").strategy_version)
        self.file.unlink()
        reload_private_strategies()
        with self.assertRaisesRegex(ValueError, "Unknown strategy"):
            current_strategy("my_sma")
        pinned = resolve_submitted_strategy(version_one)
        self.assertEqual(before.strategy_id, pinned.strategy_id)
        self.assertEqual(20, pinned.metadata["warmup_bars"])

    def test_pinned_legacy_builder_uses_its_saved_required_argument(self):
        original = (
            EXAMPLE.with_name("rsi_momentum.py")
            .read_text()
            .replace('"rsi_momentum"', '"archived_rsi"')
        )
        self.file.write_text(original.replace("] = 2.0,\n) ->", "],\n) ->"))
        # Seed the archive with source accepted before purpose-specific defaults were required.
        self.assertEqual([], reload_sources(lambda name, source: "archived_rsi", set()))
        self.assertIn("target_multiple needs a builder default", reload_private_strategies()[0])
        pinned = resolve_submitted_strategy(
            StrategyConfig("archived_rsi", {"target_multiple": 4}, 1)
        )
        protection = pinned.require_v1_parity_model().feature_protection
        assert protection is not None
        self.assertEqual(4, protection.target_multiple)

    def test_rename_and_concurrent_reload_preserve_version(self):
        self.assertEqual([], reload_private_strategies())
        self.file.rename(self.folder / "renamed.py")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: reload_private_strategies(), range(2)))
        self.assertEqual([[], []], results)
        self.assertEqual(1, current_strategy("my_sma").strategy_version)
        (self.folder / "renamed.py").write_text("invalid(")
        self.assertEqual(1, len(reload_private_strategies()))
        self.assertEqual(1, current_strategy("my_sma").strategy_version)

    def test_fresh_worker_resolves_imports_without_private_folder(self):
        self.file.write_text(
            self.original.replace(
                "from typing import", "import strategies.examples.sma_crossover\nfrom typing import"
            )
        )
        self.assertEqual([], reload_private_strategies())
        self.file.unlink()
        self.assertEqual([], reload_private_strategies())
        environment = os.environ.copy()
        environment.pop("STRATEGY_PRIVATE_DIR")
        subprocess.run(
            [
                sys.executable,
                "-c",
                "from domain.types import StrategyConfig\n"
                "from adapters.strategy_catalog import resolve_submitted_strategy\n"
                "config = StrategyConfig('my_sma', {}, 1)\n"
                "assert resolve_submitted_strategy(config).strategy_id == 'my_sma'",
            ],
            env=environment,
            check=True,
        )

    def test_copy_with_builtin_or_duplicate_id_reports_file(self):
        self.assertEqual([], reload_private_strategies())
        (self.folder / "duplicate.py").write_text(self.original)
        (self.folder / "example.py").write_bytes(EXAMPLE.read_bytes())
        errors = reload_private_strategies()
        self.assertEqual(2, len(errors))
        self.assertTrue(all("Duplicate strategy ID" in error for error in errors))
