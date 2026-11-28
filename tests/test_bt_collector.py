from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

from collection.bt_collector import BtCollector
from collection.bt_scanner import BtScanner
from config import BT_DATABASE_PATH
from model import BleReport, BluetoothReports, BtScan, ClassicReport, ScanError
from storage.bt_database import open_bt_database, save_bt_scan
from tests.helpers import TEST_BOOT
from tests.test_collector import FakeClock


class BtCollectorTests(unittest.TestCase):
    def test_fixed_period_and_distinct_scan_outcomes(self) -> None:
        clock, stop = FakeClock(), Event()
        scanner = MagicMock(spec=BtScanner)
        address = "12:34:56:78:9A:BC"
        received_elapsed_s = 63
        starts: list[int] = []
        channel_events: list[str] = []

        @contextmanager
        def open_scanner(stop: Event) -> Iterator[BtScanner]:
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
                            BleReport(
                                0, address, received_elapsed_s, 0, -80, b"public"
                            ),
                            BleReport(
                                1, address, received_elapsed_s, 2, None, b"random"
                            ),
                        ),
                        (ClassicReport(address, received_elapsed_s, -60, b"classic"),),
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

        def save(connection: sqlite3.Connection, scan: BtScan) -> int:
            scan_id = save_bt_scan(connection, scan)
            clock.now += 500
            return scan_id

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("collection.bt_collector.open_bt_scanner", open_scanner),
            patch("collection.bt_collector.save_bt_scan", save),
            self.assertLogs("collection.bt_collector", level="WARNING"),
        ):
            database = Path(directory) / BT_DATABASE_PATH.name
            status_path = Path(directory) / "bt-status.json"

            def ready() -> None:
                self.assertEqual(channel_events, ["open"])
                self.assertTrue(database.exists())
                self.assertTrue(json.loads(status_path.read_text())["running"])

            BtCollector(
                database, stop, status_path=status_path, boot=TEST_BOOT, clock=clock
            ).run(ready=ready)
            self.assertEqual(starts, [0, 60_500, 120_500, 180_000])
            self.assertEqual(durations, [60.0, 59.5, 59.5, 60.0])
            self.assertEqual(channel_events, ["open", "close", "open", "close"])
            state = json.loads(status_path.read_text())
            self.assertFalse(state["running"])
            self.assertEqual(state["last_scan_id"], 4)
            self.assertEqual(state["last_scan_status"], "cancelled")
            self.assertEqual(state["boot_number"], 1)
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
                        "SELECT finished_elapsed_s, status, error FROM scan ORDER BY id"
                    ).fetchall(),
                    [
                        (60, "success", None),
                        (120, "success", None),
                        (
                            130,
                            "timeout",
                            "controller timeout",
                        ),
                        (185, "cancelled", "signal"),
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
                            63,
                            0,
                            -80,
                            b"public",
                        ),
                        (
                            2,
                            1,
                            address,
                            63,
                            2,
                            None,
                            b"random",
                        ),
                    ],
                )

    def test_observation_insert_failure_rolls_back_entire_scan(self) -> None:
        timestamp = 10
        report = BleReport(0, "AA:BB:CC:DD:EE:FF", timestamp, 2, -70, b"data")
        scan = BtScan(
            timestamp,
            timestamp,
            TEST_BOOT,
            "success",
            None,
            (report, report),
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            open_bt_database(Path(directory) / "bt.sqlite3") as connection,
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                save_bt_scan(connection, scan)
            self.assertEqual(connection.execute("SELECT * FROM scan").fetchall(), [])
            self.assertEqual(connection.execute("SELECT * FROM boot").fetchall(), [])
            self.assertEqual(
                connection.execute("SELECT * FROM observation").fetchall(), []
            )
