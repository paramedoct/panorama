"""Wi-Fi scan and observation storage."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import TracebackType

from radio.wlan.model import Observation, Scan
from storage.boots import BOOT_SCHEMA, store_boot
from storage.sqlite import create_schema, needs_schema

SCHEMA_VERSION = 6
REAL_SIGNAL_SCHEMA_VERSION = 5
READABLE_SCHEMA_VERSIONS = (REAL_SIGNAL_SCHEMA_VERSION, SCHEMA_VERSION)
_SCHEMA_NAME = "database schema version"
_SCHEMA = """
CREATE TABLE scan (
    id INTEGER PRIMARY KEY,
    device TEXT NOT NULL,
    started_elapsed_s INTEGER NOT NULL CHECK (started_elapsed_s >= 0),
    finished_elapsed_s INTEGER NOT NULL
        CHECK (finished_elapsed_s >= started_elapsed_s),
    boot_id TEXT NOT NULL REFERENCES boot(boot_id),
    status TEXT NOT NULL
        CHECK (status IN ('success', 'failed', 'timeout', 'cancelled')),
    error TEXT,
    CHECK ((status = 'success' AND error IS NULL)
        OR (status != 'success' AND error IS NOT NULL))
) STRICT;
CREATE INDEX scan_boot_time ON scan(boot_id, started_elapsed_s, id);

"""

_WIFI_SCHEMA = """
CREATE TABLE wifi_info (
    id INTEGER PRIMARY KEY,
    wifi_generations_json TEXT NOT NULL COLLATE BINARY UNIQUE
        CHECK (json_valid(wifi_generations_json)
               AND json_type(wifi_generations_json) = 'array')
);
"""

_NORMALIZED_SCHEMA = (
    _WIFI_SCHEMA
    + """
CREATE TABLE access_point (
    id INTEGER PRIMARY KEY,
    bssid TEXT NOT NULL COLLATE BINARY UNIQUE
        CHECK (length(bssid) = 17 AND bssid = lower(bssid))
);
CREATE TABLE network_name (
    id INTEGER PRIMARY KEY,
    ssid_bytes BLOB,
    ssid_display TEXT
);
CREATE UNIQUE INDEX network_name_value ON network_name (
    (ssid_bytes IS NULL), coalesce(ssid_bytes, X''),
    (ssid_display IS NULL), coalesce(ssid_display, '') COLLATE BINARY
);
CREATE TABLE security_info (
    id INTEGER PRIMARY KEY,
    security_json TEXT COLLATE BINARY
        CHECK (security_json IS NULL OR json_valid(security_json))
);
CREATE UNIQUE INDEX security_info_value ON security_info (
    (security_json IS NULL), coalesce(security_json, '') COLLATE BINARY
);
CREATE TABLE observation_profile (
    id INTEGER PRIMARY KEY,
    name_id INTEGER NOT NULL REFERENCES network_name(id),
    security_id INTEGER NOT NULL REFERENCES security_info(id),
    UNIQUE (name_id, security_id)
);
"""
)

_OBSERVATION_TABLE = """
CREATE TABLE {table} (
    scan_id INTEGER NOT NULL REFERENCES scan(id),
    ap_id INTEGER NOT NULL REFERENCES access_point(id),
    frequency_mhz INTEGER NOT NULL CHECK (frequency_mhz > 0),
    profile_id INTEGER NOT NULL REFERENCES observation_profile(id),
    signal_dbm INTEGER CHECK (signal_dbm IS NULL OR typeof(signal_dbm) = 'integer'),
    channel INTEGER,
    wifi_id INTEGER REFERENCES wifi_info(id),
    PRIMARY KEY (scan_id, ap_id, frequency_mhz)
);
"""

_OBSERVATION_INDEX = """
CREATE INDEX observation_record_address_time
    ON observation_record(ap_id, scan_id);
"""

_OBSERVATION_VIEW = """
CREATE VIEW observation AS
SELECT r.scan_id, a.bssid, r.frequency_mhz,
       n.ssid_bytes, n.ssid_display, r.signal_dbm, r.channel,
       q.security_json, w.wifi_generations_json,
       (SELECT max(value) FROM json_each(w.wifi_generations_json)) AS wifi_generation
FROM observation_record AS r
JOIN access_point AS a ON a.id = r.ap_id
JOIN observation_profile AS p ON p.id = r.profile_id
JOIN network_name AS n ON n.id = p.name_id
JOIN security_info AS q ON q.id = p.security_id
LEFT JOIN wifi_info AS w ON w.id = r.wifi_id;
"""


def _schema_statements() -> Iterator[str]:
    yield BOOT_SCHEMA
    yield from _SCHEMA.split(";")
    yield from _NORMALIZED_SCHEMA.split(";")
    yield _OBSERVATION_TABLE.format(table="observation_record")
    yield _OBSERVATION_INDEX
    yield _OBSERVATION_VIEW
    for table in (
        "access_point",
        "network_name",
        "security_info",
        "observation_profile",
        "wifi_info",
    ):
        yield (
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'immutable dictionary'); END"
        )


def _migrate_signal_to_integer(connection: sqlite3.Connection) -> None:
    connection.execute(_OBSERVATION_TABLE.format(table="observation_record_new"))
    connection.execute(
        """
        INSERT INTO observation_record_new (
            rowid, scan_id, ap_id, frequency_mhz, profile_id,
            signal_dbm, channel, wifi_id
        )
        SELECT rowid, scan_id, ap_id, frequency_mhz, profile_id,
               round(signal_dbm), channel, wifi_id
        FROM observation_record
        """
    )
    connection.execute("DROP VIEW observation")
    connection.execute("DROP TABLE observation_record")
    connection.execute(
        "ALTER TABLE observation_record_new RENAME TO observation_record"
    )
    create_schema(connection, SCHEMA_VERSION, (_OBSERVATION_INDEX, _OBSERVATION_VIEW))


def insert_observation(
    connection: sqlite3.Connection, scan_id: int, item: Observation
) -> None:
    def intern(table: str, columns: tuple[str, ...], values: tuple[object, ...]) -> int:
        # Expressions match the NULL-aware unique indexes, including empty values.
        parameters: tuple[object, ...]
        if table == "network_name":
            predicate = (
                "(ssid_bytes IS NULL) = (? IS NULL) AND "
                "coalesce(ssid_bytes, X'') = coalesce(?, X'') AND "
                "(ssid_display IS NULL) = (? IS NULL) AND "
                "coalesce(ssid_display, '') = coalesce(?, '') COLLATE BINARY"
            )
            parameters = (values[0], values[0], values[1], values[1])
        elif table == "security_info":
            predicate = (
                "(security_json IS NULL) = (? IS NULL) AND "
                "coalesce(security_json, '') = coalesce(?, '') COLLATE BINARY"
            )
            parameters = (values[0], values[0])
        else:
            predicate = " AND ".join(f"{column} IS ?" for column in columns)
            parameters = values
        row = connection.execute(
            f"SELECT id FROM {table} WHERE {predicate}", parameters
        ).fetchone()
        if row is not None:
            return int(row[0])
        cursor = connection.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            values,
        )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    ap_id = intern("access_point", ("bssid",), (item.bssid,))
    name_id = intern(
        "network_name",
        ("ssid_bytes", "ssid_display"),
        (item.ssid_bytes, item.ssid_display),
    )
    security_id = intern("security_info", ("security_json",), (item.security_json,))
    profile_id = intern(
        "observation_profile", ("name_id", "security_id"), (name_id, security_id)
    )
    wifi_id = (
        intern(
            "wifi_info",
            ("wifi_generations_json",),
            (json.dumps(sorted(set(item.wifi_generations))),),
        )
        if item.wifi_generations
        else None
    )
    connection.execute(
        "INSERT INTO observation_record "
        "(scan_id, ap_id, frequency_mhz, profile_id, signal_dbm, channel, wifi_id) "
        "VALUES (?, ?, ?, ?, round(?), ?, ?)",
        (
            scan_id,
            ap_id,
            item.frequency_mhz,
            profile_id,
            item.signal_dbm,
            item.channel,
            wifi_id,
        ),
    )


class Storage:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = path.open("a+b")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            self._lock.close()
            raise
        try:
            self.connection = sqlite3.connect(path, timeout=5)
            try:
                self.connection.execute("PRAGMA foreign_keys = ON")
                version = self.connection.execute("PRAGMA user_version").fetchone()[0]
                needs_write = version == REAL_SIGNAL_SCHEMA_VERSION or needs_schema(
                    self.connection, SCHEMA_VERSION, schema_name=_SCHEMA_NAME
                )
                mode = self.connection.execute("PRAGMA journal_mode = WAL").fetchone()[
                    0
                ]
                if mode != "wal":
                    raise RuntimeError("database does not support WAL mode")
                self.connection.execute("PRAGMA synchronous = FULL")
                if needs_write:
                    with self.connection:
                        self.connection.execute("BEGIN IMMEDIATE")
                        version = self.connection.execute(
                            "PRAGMA user_version"
                        ).fetchone()[0]
                        if version == REAL_SIGNAL_SCHEMA_VERSION:
                            _migrate_signal_to_integer(self.connection)
                        elif needs_schema(
                            self.connection, SCHEMA_VERSION, schema_name=_SCHEMA_NAME
                        ):
                            create_schema(
                                self.connection, SCHEMA_VERSION, _schema_statements()
                            )
            except BaseException:
                self.connection.close()
                raise
        except BaseException:
            self._lock.close()
            raise

    def save(self, scan: Scan) -> int:
        if scan.status != "success" and scan.observations:
            raise ValueError("incomplete scans cannot contain observations")
        with self.connection:
            store_boot(self.connection, scan.boot)
            cursor = self.connection.execute(
                "INSERT INTO scan (device, started_elapsed_s, finished_elapsed_s, "
                "boot_id, status, error) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    scan.device,
                    scan.started_elapsed_s,
                    scan.finished_elapsed_s,
                    scan.boot.boot_id,
                    scan.status,
                    scan.error,
                ),
            )
            saved_id = cursor.lastrowid
            assert saved_id is not None
            for item in scan.observations:
                insert_observation(self.connection, saved_id, item)
        return saved_id

    def close(self) -> None:
        try:
            self.connection.close()
        finally:
            self._lock.close()

    def __enter__(self) -> Storage:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
