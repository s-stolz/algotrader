"""Combine installed builders with the installation's accepted source revisions."""

import inspect
import os
from functools import lru_cache
from pathlib import Path

from domain.types import StrategyConfig
from strategies import registry
from strategies.base import StrategyDefinition
from strategies.registry import RegisteredStrategy, StrategyVersionUnavailableError

from adapters.source_archive import read_sources, reload_sources, retain_examples


@lru_cache(maxsize=1)
def _reserve_examples(archive_dir: str) -> set[str]:
    examples = []
    for entry in registry.registered_strategies().values():
        if entry.builder.__module__.startswith("strategies.examples."):
            path = Path(inspect.getfile(inspect.unwrap(entry.builder)))
            examples.append(
                (entry.strategy_id, entry.strategy_version, path.name, path.read_bytes())
            )
    return retain_examples(examples)


def _installed() -> dict[str, RegisteredStrategy]:
    entries = registry.registered_strategies()
    if "STRATEGY_PRIVATE_DIR" in os.environ:
        for identity in _reserve_examples(os.environ.get("STRATEGY_ARCHIVE_DIR", "")):
            entries.pop(identity, None)
    return entries


def reload_private_strategies() -> list[str]:
    return reload_sources(
        lambda name, source: registry.load_source(name, source).strategy_id, set(_installed())
    )


def current_strategy(strategy_id: str) -> RegisteredStrategy:
    entry = _installed().get(strategy_id)
    if entry is not None:
        return entry
    rows = read_sources(strategy_id)
    if rows:
        return registry.load_revision(rows[0])
    raise ValueError(f"Unknown strategy_id {strategy_id!r}")


def strategy_catalog() -> list[dict[str, object]]:
    entries = _installed()
    for row in read_sources():
        if row[0] in entries:
            continue
        try:
            entries[row[0]] = registry.load_revision(row)
        except Exception:
            # A private source can lose an import after an engine upgrade.
            continue
    return registry.strategy_catalog(entries)


def resolve_strategy_and_parameters(
    config: StrategyConfig,
) -> tuple[StrategyDefinition, StrategyConfig]:
    return registry.build_strategy(config, current_strategy(config.strategy_id))


def resolve_strategy(config: StrategyConfig) -> StrategyDefinition:
    return resolve_strategy_and_parameters(config)[0]


def resolve_submitted_strategy(config: StrategyConfig) -> StrategyDefinition:
    installed = _installed()
    rows = read_sources(config.strategy_id, config.strategy_version)
    if rows:
        return registry.resolve_revision(config, rows[0])
    entry = installed.get(config.strategy_id)
    if entry is None:
        raise StrategyVersionUnavailableError("strategy_version_unavailable")
    return registry.build_strategy(config, entry)[0]
