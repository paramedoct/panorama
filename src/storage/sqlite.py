from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path


def connect_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def needs_schema(
    connection: sqlite3.Connection, expected_version: int, *, schema_name: str
) -> bool:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version == expected_version:
        return False
    if version != 0:
        raise RuntimeError(f"unsupported {schema_name}: {version}")
    if connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' LIMIT 1"
    ).fetchone():
        raise RuntimeError("refusing to initialize an unversioned database")
    return True


def create_schema(
    connection: sqlite3.Connection, version: int, statements: Iterable[str]
) -> None:
    # Execute statements within the caller's transaction.
    for statement in statements:
        if statement.strip():
            connection.execute(statement)
    connection.execute(f"PRAGMA user_version = {version}")
