from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from commands import main
from model import Boot, ScanStatus
from radio.bt.database import open_bt_database, save_bt_scan
from radio.bt.model import BleReport, BtLocalName, BtScan, ClassicReport
from radio.wlan.config import WlanConfig
from radio.wlan.database import READABLE_SCHEMA_VERSIONS, Storage
from radio.wlan.model import Observation
from storage.history import ObservationCount, list_observation_counts, summarize
from tests.helpers import TEST_BOOT, sample_scan


class HistoryTests(unittest.TestCase):
    def test_summary_orders_by_boot_and_elapsed_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history"
            self.assertEqual(
                summarize(path, schema_versions=READABLE_SCHEMA_VERSIONS),
                {"available": False},
            )
            self.assertFalse(path.exists())
            second = Boot("second", 2)
            with Storage(path) as store:
                empty = summarize(path, schema_versions=READABLE_SCHEMA_VERSIONS)
                self.assertEqual(empty["counts_by_status"], {})
                self.assertIsNone(empty["last_scan"])
                self.assertIsNone(empty["last_error"])
                statuses: tuple[ScanStatus, ...] = ("failed", "timeout", "cancelled")
                for elapsed, status in enumerate(statuses, 200):
                    store.save(
                        replace(
                            sample_scan(),
                            status=status,
                            error=status,
                            started_elapsed_s=elapsed - 1,
                            finished_elapsed_s=elapsed,
                        )
                    )
                store.save(replace(sample_scan(), boot=second, finished_elapsed_s=2))
                store.save(replace(sample_scan(), boot=second))
            summary = summarize(path, schema_versions=READABLE_SCHEMA_VERSIONS)
            self.assertEqual(summary["successful_scans"], 2)
            self.assertEqual(summary["failed_scans"], 3)
            self.assertEqual(
                summary["counts_by_status"],
                {"failed": 1, "timeout": 1, "cancelled": 1, "success": 2},
            )
            self.assertEqual(
                summary["last_scan"],
                {
                    "id": 4,
                    "boot_id": "second",
                    "boot_number": 2,
                    "elapsed_s": 2,
                    "status": "success",
                    "error": None,
                },
            )
            self.assertEqual(
                summary["last_error"],
                {
                    "id": 3,
                    "boot_id": TEST_BOOT.boot_id,
                    "boot_number": 1,
                    "elapsed_s": 202,
                    "status": "cancelled",
                    "error": "cancelled",
                },
            )

    def test_wlan_counts_scans_and_uses_strongest_rssi_in_the_latest_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            wlan = Path(directory) / "wlan.sqlite3"
            bt = Path(directory) / "bt.sqlite3"
            known = Observation("aa:bb:cc:dd:ee:ff", 2412, b"alpha", "alpha", -20)
            second_ap = replace(known, bssid="00:11:22:33:44:55")
            hidden = Observation("11:22:33:44:55:66", 2412, b"", signal_dbm=-75)
            unknown = Observation("22:33:44:55:66:77", 2412)
            with Storage(wlan) as store:
                store.save(
                    sample_scan(
                        known, second_ap, replace(known, frequency_mhz=5180), hidden
                    )
                )
                store.save(
                    sample_scan(
                        replace(known, signal_dbm=-67.25),
                        replace(second_ap, signal_dbm=-50.5),
                        replace(hidden, ssid_bytes=None, signal_dbm=None),
                        unknown,
                    )
                )
                store.save(replace(sample_scan(known), boot=Boot("another", 2)))
            self.assertCountEqual(
                list_observation_counts(wlan, bt, TEST_BOOT.boot_id),
                [
                    ObservationCount(2, "wlan", b"alpha", -51),
                    ObservationCount(2, "wlan", hidden.bssid, -75),
                    ObservationCount(1, "wlan", unknown.bssid),
                ],
            )
            self.assertFalse(bt.exists())

    def test_terminal_output_combines_radios_and_sorts_by_latest_rssi(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            wlan = Path(directory) / "wlan.sqlite3"
            bt = Path(directory) / "bt.sqlite3"
            address = "AA:BB:CC:DD:EE:FF"
            classic_address = "11:22:33:44:55:66"
            boot = Boot("current", 2)
            wifi = Observation(address.lower(), 2412, b"Cafe", signal_dbm=-45.75)
            with Storage(wlan) as store:
                for scan in (TEST_BOOT, boot, boot, boot, Boot("last-recorded", 3)):
                    store.save(replace(sample_scan(wifi), boot=scan))
            with open_bt_database(bt) as store:
                save_bt_scan(
                    store,
                    BtScan(
                        0,
                        1,
                        TEST_BOOT,
                        "success",
                        None,
                        (BleReport(0, "FF:FF:FF:FF:FF:FF", 1, 0, -40, b""),),
                    ),
                )
                for count in range(4):
                    classic = (
                        (ClassicReport(address, 1, -60, b""),) if count < 2 else ()
                    )
                    names = (
                        ((address, BtLocalName("Speaker", complete=True)),)
                        if count == 0
                        else ()
                    )
                    save_bt_scan(
                        store,
                        BtScan(
                            0,
                            1,
                            boot,
                            "success",
                            None,
                            (
                                BleReport(
                                    0,
                                    address,
                                    1,
                                    0,
                                    -70 if count == 3 else -42,
                                    b"\x04\x09Tag",
                                ),
                            ),
                            classic,
                            names,
                        ),
                    )
                save_bt_scan(
                    store,
                    BtScan(
                        0,
                        1,
                        boot,
                        "success",
                        None,
                        (
                            BleReport(1, "CA:BB:CC:DD:EE:FF", 1, 0, -71, b""),
                            BleReport(1, "4A:BB:CC:DD:EE:FF", 1, 0, -72, b""),
                            BleReport(1, "0A:BB:CC:DD:EE:FF", 1, 0, -73, b""),
                        ),
                        (ClassicReport(classic_address, 1, None, b""),),
                    ),
                )
            output = io.StringIO()
            with (
                patch("commands.WLAN_CONFIG", WlanConfig(database_path=wlan)),
                patch("commands.BT_DATABASE_PATH", bt),
                patch("commands.read_boot_id", return_value=boot.boot_id),
                redirect_stdout(output),
            ):
                self.assertEqual(main(["log"]), 0)
            self.assertEqual(
                [line.split(maxsplit=3) for line in output.getvalue().splitlines()],
                [
                    ["COUNT", "TYPE", "RSSI", "NAME"],
                    ["3", "wlan", "-46", "Cafe"],
                    ["2", "classic", "-60", "Speaker"],
                    ["4", "public", "-70", "Tag"],
                    ["1", "static", "-71", "CA:BB:CC:DD:EE:FF"],
                    ["1", "rpa", "-72", "4A:BB:CC:DD:EE:FF"],
                    ["1", "nrpa", "-73", "0A:BB:CC:DD:EE:FF"],
                    ["1", "classic", "-", classic_address],
                ],
            )

    def test_terminal_output_escapes_controls_and_keeps_raw_ssids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wlan.sqlite3"
            with Storage(path) as store:
                for raw in (b"line\n\x1b[31m", b"\xff", b"\xfe"):
                    store.save(sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412, raw)))
            output = io.StringIO()
            with (
                patch("commands.WLAN_CONFIG", WlanConfig(database_path=path)),
                patch("commands.BT_DATABASE_PATH", path.with_name("bt.sqlite3")),
                patch("commands.read_boot_id", return_value=TEST_BOOT.boot_id),
                redirect_stdout(output),
            ):
                self.assertEqual(main(["log"]), 0)
            text = output.getvalue()
            self.assertIn(r"line\n\x1b[31m", text)
            self.assertIn("<hex:ff>", text)
            self.assertIn("<hex:fe>", text)
            self.assertNotIn("\x1b", text)

    def test_missing_databases_are_read_only_and_old_boot_is_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            wlan = Path(directory) / "wlan.sqlite3"
            bt = Path(directory) / "bt.sqlite3"
            self.assertEqual(list_observation_counts(wlan, bt, "current"), [])
            self.assertFalse(wlan.exists())
            self.assertFalse(bt.exists())
            with Storage(wlan) as store:
                store.save(sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412)))
            self.assertEqual(list_observation_counts(wlan, bt, "current"), [])

    def test_log_rejects_previous_detail_options(self) -> None:
        for option in (
            "--limit",
            "--bssid",
            "--scan-id",
            "--before-id",
            "--address",
            "--address-type",
        ):
            with (
                self.subTest(option=option),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as stopped,
            ):
                main(["log", option, "1"])
            self.assertEqual(stopped.exception.code, 2)
