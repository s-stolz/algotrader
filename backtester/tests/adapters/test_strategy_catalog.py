import importlib
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from adapters.strategy_catalog import resolve_strategy, strategy_catalog
from domain.types import StrategyConfig
from strategies import registry


class TestStrategyRegistry(unittest.TestCase):
    def test_local_modules_are_discovered_without_importing_supporting_directories(self) -> None:
        strategy_catalog()
        package = importlib.import_module("strategies.custom")
        module_name = "strategies.custom.local_discovery_fixture"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local_discovery_fixture.py").write_text(
                "from strategies.registry import register_strategy\n"
                "from strategies.base import StrategyDefinition\n"
                "from strategies.examples.sma_crossover import build_sma_crossover_strategy\n"
                "@register_strategy('local_discovery_fixture', 1)\n"
                "def build(*, slow_window: int = 20) -> StrategyDefinition:\n"
                "    result = build_sma_crossover_strategy(slow_window=slow_window)\n"
                "    result.strategy_id = 'local_discovery_fixture'\n"
                "    return result\n",
                encoding="utf-8",
            )
            (root / "tests").mkdir()
            (root / "tests" / "__init__.py").write_text(
                "raise AssertionError('supporting files must not be imported')\n",
                encoding="utf-8",
            )
            try:
                with ExitStack() as stack:
                    stack.enter_context(patch.object(package, "__path__", [directory]))
                    stack.enter_context(
                        patch.object(registry, "_REGISTRY", dict(registry._REGISTRY))
                    )
                    stack.enter_context(patch.object(registry, "_DISCOVERED", False))
                    importlib.invalidate_caches()
                    catalog = strategy_catalog()
                    local = next(
                        item for item in catalog if item["strategy_id"] == "local_discovery_fixture"
                    )
                    self.assertEqual(local["strategy_version"], 1)
                    resolved = resolve_strategy(
                        StrategyConfig("local_discovery_fixture", {"slow_window": 30}, 1)
                    )
                    self.assertEqual(resolved.metadata["warmup_bars"], 30)
                    self.assertNotIn("strategies.custom.tests", sys.modules)
            finally:
                sys.modules.pop(module_name, None)
                if hasattr(package, "local_discovery_fixture"):
                    delattr(package, "local_discovery_fixture")
                importlib.invalidate_caches()
