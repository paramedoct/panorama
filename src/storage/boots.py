from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

BOOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS boot (
    boot_id TEXT NOT NULL PRIMARY KEY,
    boot_number INTEGER NOT NULL UNIQUE CHECK (boot_number > 0)
) STRICT
"""


@dataclass(frozen=True)
class Boot:
    boot_id: str
    boot_number: int


def read_boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def register_boot(path: Path, boot_id: str) -> Boot:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(BOOT_SCHEMA)
        row = connection.execute(
            "SELECT boot_number FROM boot WHERE boot_id = ?", (boot_id,)
        ).fetchone()
        if row is None:
            row = connection.execute(
                "INSERT INTO boot (boot_id, boot_number) "
                "SELECT ?, coalesce(max(boot_number), 0) + 1 FROM boot "
                "RETURNING boot_number",
                (boot_id,),
            ).fetchone()
        assert row is not None
        return Boot(boot_id, int(row[0]))
