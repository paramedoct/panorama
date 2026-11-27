from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC
from pathlib import Path

from model import BleLocalName, BleScan, ble_local_name

_NAME_SCHEMA_VERSION = 1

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
CREATE TABLE IF NOT EXISTS advertised_name (
    address_type INTEGER NOT NULL,
    address TEXT NOT NULL,
    name TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    PRIMARY KEY (address_type, address)
) STRICT, WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS classic_observation (
    scan_id INTEGER NOT NULL REFERENCES scan(id),
    address TEXT NOT NULL,
    received_at TEXT NOT NULL,
    rssi_dbm INTEGER,
    inquiry_data BLOB NOT NULL,
    PRIMARY KEY (scan_id, address)
) STRICT, WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS classic_observation_address
    ON classic_observation (address, received_at);
CREATE TABLE IF NOT EXISTS classic_name (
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


def _names_from_observations(
    connection: sqlite3.Connection,
) -> Iterator[tuple[int, str, BleLocalName]]:
    for address_type, address, data in connection.execute(
        "SELECT address_type, address, advertising_data "
        "FROM observation ORDER BY scan_id"
    ):
        name = ble_local_name(data)
        if name is not None:
            yield address_type, address, name


def _schema_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def read_ble_names(connection: sqlite3.Connection) -> dict[tuple[int, str], str]:
    if _schema_version(connection) >= _NAME_SCHEMA_VERSION:
        return {
            (address_type, address): name
            for address_type, address, name in connection.execute(
                "SELECT address_type, address, name FROM advertised_name"
            )
        }
    # A reader can open an older database before the collector upgrades it.
    previous: dict[tuple[int, str], BleLocalName] = {}
    for address_type, address, name in _names_from_observations(connection):
        identity = (address_type, address)
        if identity not in previous or name.complete >= previous[identity].complete:
            previous[identity] = name
    return {identity: name.text for identity, name in previous.items()}


@contextmanager
def open_ble_database(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        with connection:
            connection.executescript(_SCHEMA)
            if _schema_version(connection) < _NAME_SCHEMA_VERSION:
                connection.executemany(
                    _UPSERT_NAME,
                    (
                        (address_type, address, name.text, name.complete)
                        for address_type, address, name in _names_from_observations(
                            connection
                        )
                    ),
                )
                connection.execute(f"PRAGMA user_version = {_NAME_SCHEMA_VERSION}")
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
        connection.executemany(
            _UPSERT_NAME,
            (
                (report.address_type, report.address, name.text, name.complete)
                for report in scan.reports
                if (
                    name := report.local_name or ble_local_name(report.advertising_data)
                )
                is not None
            ),
        )
        connection.executemany(
            """
            INSERT INTO classic_observation (
                scan_id, address, received_at, rssi_dbm, inquiry_data
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                (
                    scan_id,
                    report.address,
                    report.received_at.astimezone(UTC).isoformat(
                        timespec="microseconds"
                    ),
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
