from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC
from pathlib import Path

from model import BleScan

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS scan (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('success', 'failed', 'timeout', 'cancelled')),
    error TEXT CHECK ((status = 'success') = (error IS NULL))
) STRICT;
CREATE TABLE IF NOT EXISTS observation (
    scan_id INTEGER NOT NULL REFERENCES scan(id),
    address_type INTEGER NOT NULL,
    address TEXT NOT NULL,
    received_at TEXT NOT NULL,
    advertising_type INTEGER NOT NULL,
    rssi_dbm INTEGER,
    advertising_data BLOB NOT NULL,
    PRIMARY KEY (scan_id, address_type, address)
) STRICT, WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS observation_address
    ON observation (address_type, address, received_at);
COMMIT;
"""


@contextmanager
def open_ble_database(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(_SCHEMA)
        yield connection


def save_ble_scan(connection: sqlite3.Connection, scan: BleScan) -> int:
    with connection:
        result = connection.execute(
            "INSERT INTO scan (started_at, finished_at, status, error) "
            "VALUES (?, ?, ?, ?)",
            (scan.started_at, scan.finished_at, scan.status, scan.error),
        )
        scan_id = result.lastrowid
        assert scan_id is not None
        connection.executemany(
            """
            INSERT INTO observation (
                scan_id, address_type, address, received_at, advertising_type,
                rssi_dbm, advertising_data
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    scan_id,
                    report.address_type,
                    report.address,
                    report.received_at.astimezone(UTC).isoformat(
                        timespec="microseconds"
                    ),
                    report.advertising_type,
                    report.rssi_dbm,
                    report.advertising_data,
                )
                for report in scan.reports
            ),
        )
    return scan_id
