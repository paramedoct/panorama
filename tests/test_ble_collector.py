from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

from collection.ble_collector import BleCollector
from collection.ble_scanner import BleScanner
from config import BLE_DATABASE_PATH
from model import BleReport, BleScan, BluetoothReports, ClassicReport, ScanError
from storage.ble_database import open_ble_database, save_ble_scan
from tests.test_collector import FakeClock


class BleCollectorTests(unittest.TestCase):
    def test_fixed_period_and_distinct_scan_outcomes(self) -> None:
        clock, stop = FakeClock(), Event()
        scanner = MagicMock(spec=BleScanner)
        address = "12:34:56:78:9A:BC"
        received_at = datetime(2026, 1, 1, 0, 1, 3, tzinfo=UTC)
        starts: list[int] = []
        channel_events: list[str] = []

        @contextmanager
        def open_scanner(stop: Event) -> Iterator[BleScanner]:
            channel_events.append("open")
            try:
                yield scanner
            finally:
                channel_events.append("close")

        durations: list[float] = []

        def collect(duration_s: float, stop: Event) -> BluetoothReports:
            starts.append(clock.now)
            durations.append(duration_s)
            match len(starts):
                case 1:
                    clock.now += round(duration_s * 1_000)
                    return BluetoothReports()
                case 2:
                    clock.now += round(duration_s * 1_000)
                    return BluetoothReports(
                        (
                            BleReport(0, address, received_at, 0, -80, b"public"),
                            BleReport(1, address, received_at, 2, None, b"random"),
                        ),
                        (ClassicReport(address, received_at, -60, b"classic"),),
                    )
                case 3:
                    clock.now += 10_000
                    raise ScanError("controller timeout", "timeout")
                case 4:
                    clock.now += 5_000
                    stop.set()
                    raise ScanError("signal", "cancelled")
                case _:
                    raise AssertionError("unexpected scan")

        scanner.collect.side_effect = collect

        def save(connection: sqlite3.Connection, scan: BleScan) -> int:
            scan_id = save_ble_scan(connection, scan)
            clock.now += 500
            return scan_id

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("collection.ble_collector.open_ble_scanner", open_scanner),
            patch("collection.ble_collector.save_ble_scan", save),
            self.assertLogs("collection.ble_collector", level="WARNING"),
        ):
            database = Path(directory) / BLE_DATABASE_PATH.name
            status_path = Path(directory) / "ble-status.json"

            def ready() -> None:
                self.assertEqual(channel_events, ["open"])
                self.assertTrue(database.exists())
                self.assertTrue(json.loads(status_path.read_text())["running"])

            BleCollector(database, stop, status_path=status_path, clock=clock).run(
                ready=ready
            )
            self.assertEqual(starts, [0, 60_500, 120_500, 180_000])
            self.assertEqual(durations, [60.0, 59.5, 59.5, 60.0])
            self.assertEqual(channel_events, ["open", "close", "open", "close"])
            state = json.loads(status_path.read_text())
            self.assertFalse(state["running"])
            self.assertEqual(state["last_scan_id"], 4)
            self.assertEqual(state["last_scan_status"], "cancelled")
            self.assertEqual(state["last_error"], "signal")
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT scan_id, address, rssi_dbm, inquiry_data "
                        "FROM classic_observation"
                    ).fetchall(),
                    [(2, address, -60, b"classic")],
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT finished_at, status, error FROM scan ORDER BY id"
                    ).fetchall(),
                    [
                        ("2026-01-01T00:01:00+00:00", "success", None),
                        ("2026-01-01T00:02:00+00:00", "success", None),
                        (
                            "2026-01-01T00:02:10.500000+00:00",
                            "timeout",
                            "controller timeout",
                        ),
                        ("2026-01-01T00:03:05+00:00", "cancelled", "signal"),
                    ],
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT * FROM observation ORDER BY address_type"
                    ).fetchall(),
                    [
                        (
                            2,
                            0,
                            address,
                            "2026-01-01T00:01:03.000000+00:00",
                            0,
                            -80,
                            b"public",
                        ),
                        (
                            2,
                            1,
                            address,
                            "2026-01-01T00:01:03.000000+00:00",
                            2,
                            None,
                            b"random",
                        ),
                    ],
                )

    def test_observation_insert_failure_rolls_back_entire_scan(self) -> None:
        timestamp = datetime(2026, 1, 1, tzinfo=UTC)
        report = BleReport(0, "AA:BB:CC:DD:EE:FF", timestamp, 2, -70, b"data")
        scan = BleScan(
            timestamp.isoformat(),
            timestamp.isoformat(),
            "success",
            None,
            (report, report),
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            open_ble_database(Path(directory) / "ble.sqlite3") as connection,
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                save_ble_scan(connection, scan)
            self.assertEqual(connection.execute("SELECT * FROM scan").fetchall(), [])
            self.assertEqual(
                connection.execute("SELECT * FROM observation").fetchall(), []
            )
