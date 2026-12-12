"""Read the installation's accepted catalog without opening the author's files."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import cast

from fastapi import HTTPException
from strategies import registry
from strategies.registry import RegisteredStrategy, StrategyVersionUnavailableError


def _private_revisions():
    directory = os.getenv("STRATEGY_ARCHIVE_DIR")
    if not directory:
        return []
    path = Path(directory).resolve() / "sources.sqlite3"
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='revisions'").fetchone():
                return []
            # A deleted private identity still reserves its name across example upgrades.
            return db.execute(
                "SELECT names.id, active.version, active.filename, revisions.source "
                "FROM (SELECT DISTINCT id FROM revisions WHERE shipped=0) names "
                "LEFT JOIN active USING(id) LEFT JOIN revisions USING(id, version)"
            ).fetchall()
    except sqlite3.Error as exc:
        raise HTTPException(503, "Strategy archive unavailable.") from exc


def _active() -> dict[str, RegisteredStrategy]:
    entries = registry.registered_strategies()
    for row in _private_revisions():
        entries.pop(row[0], None)
        if row[1] is not None:
            try:
                entries[row[0]] = registry.load_revision(row)
            except Exception:
                # Match Reload when a dependency disappears after an installation upgrade.
                continue
    return entries


def strategy_catalog():
    return registry.strategy_catalog(_active())


def current_strategy(strategy_id: str) -> RegisteredStrategy:
    entry = _active().get(strategy_id)
    if entry is None:
        raise StrategyVersionUnavailableError("strategy_version_unavailable")
    return entry


def parameter_labels(entry: RegisteredStrategy) -> dict[str, str]:
    [metadata] = registry.strategy_catalog({entry.strategy_id: entry})
    fields = cast(list[dict], metadata["parameters"])
    return {f["name"]: f["display_name"] for f in fields if "display_name" in f}
