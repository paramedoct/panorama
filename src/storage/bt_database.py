from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from model import BtScan, bt_local_name
from storage.boots import BOOT_SCHEMA, store_boot

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE scan (
    id INTEGER PRIMARY KEY,
    started_elapsed_s INTEGER NOT NULL CHECK (started_elapsed_s >= 0),
    finished_elapsed_s INTEGER NOT NULL
        CHECK (finished_elapsed_s >= started_elapsed_s),
    boot_id TEXT NOT NULL REFERENCES boot(boot_id),
    status TEXT NOT NULL
        CHECK (status IN ('success', 'failed', 'timeout', 'cancelled')),
    error TEXT CHECK ((status = 'success') = (error IS NULL))
) STRICT;
CREATE INDEX scan_boot_time ON scan(boot_id, started_elapsed_s, id);
CREATE TABLE observation (
    scan_id INTEGER NOT NULL REFERENCES scan(id),
    address_type INTEGER NOT NULL,
    address TEXT NOT NULL,
    received_elapsed_s INTEGER NOT NULL CHECK (received_elapsed_s >= 0),
    advertising_type INTEGER NOT NULL,
    rssi_dbm INTEGER,
    advertising_data BLOB NOT NULL,
    PRIMARY KEY (scan_id, address_type, address)
) STRICT, WITHOUT ROWID;
CREATE INDEX observation_address
    ON observation (address, address_type, scan_id);
CREATE TABLE advertised_name (
    address_type INTEGER NOT NULL,
    address TEXT NOT NULL,
    name TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    PRIMARY KEY (address_type, address)
) STRICT, WITHOUT ROWID;
CREATE TABLE classic_observation (
    scan_id INTEGER NOT NULL REFERENCES scan(id),
    address TEXT NOT NULL,
    received_elapsed_s INTEGER NOT NULL CHECK (received_elapsed_s >= 0),
    rssi_dbm INTEGER,
    inquiry_data BLOB NOT NULL,
    PRIMARY KEY (scan_id, address)
) STRICT, WITHOUT ROWID;
CREATE INDEX classic_observation_address
    ON classic_observation (address, scan_id);
CREATE TABLE classic_name (
    address TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1))
) STRICT, WITHOUT ROWID;
"""

_UPSERT_NAME = """
INSERT INTO advertised_name (address_type, address, name, complete) VALUES (?, ?, ?, ?)
ON CONFLICT (address_type, address) DO UPDATE SET
    name = excluded.name,
    complete = excluded.complete
WHERE excluded.complete >= advertised_name.complete
"""


@contextmanager
def open_bt_database(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' LIMIT 1"
                ).fetchone():
                    raise RuntimeError("refusing to initialize an unversioned database")
                connection.execute(BOOT_SCHEMA)
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f"unsupported Bluetooth database schema: {version}")
        yield connection


def save_bt_scan(connection: sqlite3.Connection, scan: BtScan) -> int:
    if scan.status != "success" and (
        scan.reports or scan.classic_reports or scan.classic_names
    ):
        raise ValueError("incomplete scans cannot contain observations")
    with connection:
        store_boot(connection, scan.boot)
        result = connection.execute(
            "INSERT INTO scan (started_elapsed_s, finished_elapsed_s, boot_id, "
            "status, error) VALUES (?, ?, ?, ?, ?)",
            (
                scan.started_elapsed_s,
                scan.finished_elapsed_s,
                scan.boot.boot_id,
                scan.status,
                scan.error,
            ),
        )
        scan_id = result.lastrowid
        assert scan_id is not None
        connection.executemany(
            """
            INSERT INTO observation (
                scan_id, address_type, address, received_elapsed_s, advertising_type,
                rssi_dbm, advertising_data
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    scan_id,
                    report.address_type,
                    report.address,
                    report.received_elapsed_s,
                    report.advertising_type,
                    report.rssi_dbm,
                    report.advertising_data,
                )
                for report in scan.reports
            ),
        )
        connection.executemany(
            _UPSERT_NAME,
            (
                (report.address_type, report.address, name.text, name.complete)
                for report in scan.reports
                if (name := report.local_name or bt_local_name(report.advertising_data))
                is not None
            ),
        )
        connection.executemany(
            """
            INSERT INTO classic_observation (
                scan_id, address, received_elapsed_s, rssi_dbm, inquiry_data
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                (
                    scan_id,
                    report.address,
                    report.received_elapsed_s,
                    report.rssi_dbm,
                    report.inquiry_data,
                )
                for report in scan.classic_reports
            ),
        )
        connection.executemany(
            """
            INSERT INTO classic_name (address, name, complete) VALUES (?, ?, ?)
            ON CONFLICT (address) DO UPDATE SET
                name = excluded.name,
                complete = excluded.complete
            WHERE excluded.complete >= classic_name.complete
            """,
            (
                (address, name.text, name.complete)
                for address, name in scan.classic_names
            ),
        )
    return scan_id
