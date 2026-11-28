from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from radio.bt.database import open_bt_database
from radio.wlan.database import READABLE_SCHEMA_VERSIONS, SCHEMA_VERSION, Storage
from radio.wlan.model import Observation
from storage.heatmap import read_signal_bins
from storage.history import list_observation_counts, summarize
from tests.helpers import TEST_BOOT, sample_scan


class StorageTests(unittest.TestCase):
    def test_history_empty_failure_and_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            original = Observation("aa:bb:cc:dd:ee:ff", 2412, b"\xff", "\ufffd", -50.5)
            with Storage(path) as storage:
                self.assertEqual(
                    storage.connection.execute("PRAGMA foreign_keys").fetchone()[0], 1
                )
                self.assertEqual(
                    storage.connection.execute("PRAGMA synchronous").fetchone()[0], 2
                )
                self.assertEqual(
                    storage.connection.execute("PRAGMA journal_mode").fetchone()[0],
                    "wal",
                )
                storage.save(sample_scan(original))
                storage.save(sample_scan())
                storage.save(replace(sample_scan(), status="failed", error="busy"))
            with Storage(path) as storage:
                storage.save(
                    sample_scan(
                        replace(
                            original,
                            ssid_bytes=b"changed",
                            ssid_display="changed",
                            signal_dbm=-70,
                        )
                    )
                )
                rows = storage.connection.execute(
                    "SELECT ssid_bytes, signal_dbm, typeof(signal_dbm) "
                    "FROM observation ORDER BY scan_id"
                ).fetchall()
                self.assertEqual(
                    rows, [(b"\xff", -51, "integer"), (b"changed", -70, "integer")]
                )
                self.assertEqual(
                    storage.connection.execute(
                        "SELECT status FROM scan ORDER BY id"
                    ).fetchall(),
                    [("success",), ("success",), ("failed",), ("success",)],
                )

    def test_version_five_signal_values_are_read_and_migrated_as_integers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            wlan = Path(directory) / "wlan.sqlite3"
            bt = wlan.with_name("bt.sqlite3")
            boots = wlan.with_name("boots.sqlite3")
            item = Observation("aa:bb:cc:dd:ee:ff", 2412, b"legacy", channel=1)
            with Storage(wlan) as storage:
                for _ in range(3):
                    storage.save(sample_scan(item))
                connection = storage.connection
                view = connection.execute(
                    "SELECT sql FROM sqlite_schema WHERE name = 'observation'"
                ).fetchone()[0]
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute("DROP VIEW observation")
                    connection.execute(
                        "ALTER TABLE observation_record DROP COLUMN signal_dbm"
                    )
                    connection.execute(
                        "ALTER TABLE observation_record ADD COLUMN signal_dbm REAL"
                    )
                    connection.execute(
                        "UPDATE observation_record SET signal_dbm = "
                        "CASE scan_id WHEN 1 THEN -65.1 WHEN 2 THEN -54.5 END"
                    )
                    connection.execute(view)
                    connection.execute("PRAGMA user_version = 5")

            self.assertEqual(
                summarize(wlan, schema_versions=READABLE_SCHEMA_VERSIONS)[
                    "successful_scans"
                ],
                3,
            )
            reading = list_observation_counts(wlan, bt, TEST_BOOT.boot_id)[0].rssi_dbm
            self.assertEqual(reading, -55)
            self.assertIs(type(reading), int)
            expected_bins = {
                (TEST_BOOT.boot_number, -65): 1,
                (TEST_BOOT.boot_number, -55): 1,
            }
            self.assertEqual(
                read_signal_bins(wlan, bt, boots, limit=1)[1][0], expected_bins
            )
            with closing(sqlite3.connect(wlan)) as reader:
                self.assertEqual(reader.execute("PRAGMA user_version").fetchone(), (5,))

            with Storage(wlan) as storage:
                connection = storage.connection
                self.assertEqual(
                    connection.execute("PRAGMA user_version").fetchone(),
                    (SCHEMA_VERSION,),
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT scan_id, ssid_bytes, channel, signal_dbm, "
                        "typeof(signal_dbm) FROM observation ORDER BY scan_id"
                    ).fetchall(),
                    [
                        (1, b"legacy", 1, -65, "integer"),
                        (2, b"legacy", 1, -55, "integer"),
                        (3, b"legacy", 1, None, "null"),
                    ],
                )
                self.assertEqual(
                    connection.execute("PRAGMA foreign_key_check").fetchall(), []
                )
            self.assertEqual(
                read_signal_bins(wlan, bt, boots, limit=1)[1][0], expected_bins
            )

    def test_legacy_schema_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            for version in (1, 2, 3, 4):
                with closing(sqlite3.connect(path)) as connection:
                    connection.execute(f"PRAGMA user_version = {version}")
                with self.assertRaisesRegex(
                    RuntimeError, "unsupported database schema"
                ):
                    Storage(path)
                with self.assertRaisesRegex(
                    RuntimeError, "unsupported database schema"
                ):
                    summarize(path, schema_versions=READABLE_SCHEMA_VERSIONS)

    def test_rollback_on_invalid_observation_and_disk_full(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            Storage(Path(directory) / "history.db") as storage,
        ):
            good = Observation("aa:bb:cc:dd:ee:ff", 2412)
            with self.assertRaises(sqlite3.IntegrityError):
                storage.save(sample_scan(good, replace(good, frequency_mhz=-1)))
            self.assertEqual(
                storage.connection.execute("SELECT count(*) FROM scan").fetchone()[0], 0
            )
            storage.connection.execute("PRAGMA max_page_count = 10")
            huge = replace(good, ssid_bytes=b"x" * 1_000_000)
            with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
                storage.save(sample_scan(huge))
            self.assertEqual(
                storage.connection.execute("SELECT count(*) FROM scan").fetchone()[0], 0
            )
            storage.save(sample_scan(good))

    def test_schema_creation_rolls_back_on_conflicting_view(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for kind, open_database in (("wlan", Storage), ("bt", open_bt_database)):
                with self.subTest(kind=kind):
                    path = Path(directory) / f"{kind}.db"
                    with closing(sqlite3.connect(path)) as connection:
                        connection.execute("CREATE VIEW observation AS SELECT 1")
                    with (
                        self.assertRaises(sqlite3.OperationalError),
                        open_database(path),
                    ):
                        pass
                    with closing(sqlite3.connect(path)) as connection:
                        self.assertEqual(
                            connection.execute("PRAGMA user_version").fetchone(), (0,)
                        )
                        self.assertEqual(
                            connection.execute(
                                "SELECT name FROM sqlite_schema"
                            ).fetchall(),
                            [("observation",)],
                        )

    def test_reject_unknown_schema_and_partial_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("PRAGMA user_version = 99")
            with self.assertRaisesRegex(RuntimeError, "version"):
                Storage(path)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("PRAGMA user_version = 0")
                connection.execute("CREATE TABLE unrelated (id INTEGER)")
            with self.assertRaisesRegex(RuntimeError, "unversioned"):
                Storage(path)
            with (
                Storage(path.with_name("new.db")) as storage,
                self.assertRaises(ValueError),
            ):
                storage.save(
                    replace(
                        sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412)),
                        status="timeout",
                        error="timeout",
                    )
                )
