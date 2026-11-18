"""Installation-local source revisions shared by the API and execution workers."""

from __future__ import annotations

import os
import sqlite3
import traceback
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path


def archive_path() -> Path | None:
    directory = os.environ.get("STRATEGY_ARCHIVE_DIR")
    return Path(directory) / "sources.sqlite3" if directory else None


def read_sources(
    strategy_id: str | None = None, version: int | None = None
) -> list[tuple[str, int, str, bytes]]:
    path = archive_path()
    if path is None or not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='revisions'").fetchone():
            return []
        if version is not None:
            return db.execute(
                "SELECT id, version, filename, source FROM revisions WHERE id=? AND version=?",
                (strategy_id, version),
            ).fetchall()
        query = (
            "SELECT id, version, active.filename, source FROM revisions "
            "JOIN active USING(id, version)"
        )
        if strategy_id is None:
            return db.execute(query).fetchall()
        return db.execute(query + " WHERE id=?", (strategy_id,)).fetchall()


@contextmanager
def _write_archive(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS revisions (id TEXT, version INTEGER, filename TEXT,"
            " source BLOB, shipped INTEGER DEFAULT 0, PRIMARY KEY(id, version))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS active (id TEXT PRIMARY KEY,"
            " version INTEGER, filename TEXT)"
        )
        yield db


def retain_examples(examples: list[tuple[str, int, str, bytes]]) -> set[str]:
    """Reserve released IDs and keep their source available after an upgrade."""
    path = archive_path()
    if path is None or "STRATEGY_PRIVATE_DIR" not in os.environ:
        return set()
    # A private identity predating a newly shipped example keeps its history.
    with _write_archive(path) as db:
        private_ids = {
            row[0] for row in db.execute("SELECT DISTINCT id FROM revisions WHERE shipped=0")
        }
        db.executemany(
            "INSERT OR IGNORE INTO revisions (id,version,filename,source,shipped)"
            " VALUES (?,?,?,?,1)",
            (row for row in examples if row[0] not in private_ids),
        )
    return private_ids


def reload_sources(identify: Callable[[str, bytes], str], reserved: set[str]) -> list[str]:
    path = archive_path()
    if path is None:
        raise ValueError("Private strategy folders are available in release installations.")
    directory = Path(os.environ["STRATEGY_PRIVATE_DIR"])
    errors: list[str] = []
    with _write_archive(path) as db:
        reserved = reserved | {
            row[0] for row in db.execute("SELECT DISTINCT id FROM revisions WHERE shipped=1")
        }
        files = sorted(p for p in directory.iterdir() if p.suffix == ".py" and p.is_file())
        previous = dict(db.execute("SELECT filename,id FROM active"))
        names = {p.name for p in files}
        for filename, identity in previous.items():
            if filename not in names:
                db.execute("DELETE FROM active WHERE id=?", (identity,))
        owners = {identity: name for name, identity in previous.items() if name in names}
        for file in files:
            try:
                source = file.read_bytes()
                identity = identify(file.name, source)
                if identity in reserved or owners.get(identity, file.name) != file.name:
                    raise ValueError(f"Duplicate strategy ID {identity!r}")
            except Exception as exc:
                errors.append(_file_error(file.name, exc))
                continue
            old_id = previous.get(file.name)
            if old_id and old_id != identity:
                db.execute("DELETE FROM active WHERE id=?", (old_id,))
                owners.pop(old_id, None)
            owners[identity] = file.name
            latest = db.execute(
                "SELECT version, source FROM revisions WHERE id=? ORDER BY version DESC LIMIT 1",
                (identity,),
            ).fetchone()
            if latest and latest[1] == source:
                version = latest[0]
            else:
                version = latest[0] + 1 if latest else 1
                db.execute(
                    "INSERT INTO revisions (id,version,filename,source) VALUES (?,?,?,?)",
                    (identity, version, file.name, source),
                )
            db.execute(
                "INSERT OR REPLACE INTO active VALUES (?,?,?)", (identity, version, file.name)
            )
    return errors


def _file_error(filename: str, error: BaseException) -> str:
    if isinstance(error, SyntaxError):
        return f"{filename}:{error.lineno}: {error.msg}"
    frames = traceback.extract_tb(error.__traceback__)
    for frame in reversed(frames):
        if frame.filename == filename:
            return f"{filename}:{frame.lineno}: {error}"
    return f"{filename}: {error}"
