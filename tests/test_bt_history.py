from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from model import BleReport, Boot, BtLocalName, BtScan, ClassicReport
from storage.bt_database import open_bt_database, save_bt_scan
from storage.history import ObservationCount, list_observation_counts
from tests.helpers import TEST_BOOT

_ADDRESS = "AA:BB:CC:DD:EE:FF"


class BtHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bt = root / "bt.sqlite3"
        self.wlan = root / "wlan.sqlite3"

    def test_counts_use_current_boot_and_keep_bluetooth_identities_distinct(
        self,
    ) -> None:
        public = BleReport(0, _ADDRESS, 1, 0, -48, b"")
        random = BleReport(1, _ADDRESS, 1, 0, -47, b"")
        classic = ClassicReport(_ADDRESS, 1, -65, b"")
        with open_bt_database(self.bt) as connection:
            save_bt_scan(
                connection,
                BtScan(0, 1, TEST_BOOT, "success", None, (public, random), (classic,)),
            )
            save_bt_scan(
                connection, BtScan(0, 1, TEST_BOOT, "success", None, (public,))
            )
            save_bt_scan(
                connection, BtScan(0, 1, Boot("another", 2), "success", None, (public,))
            )
        self.assertCountEqual(
            list_observation_counts(self.wlan, self.bt, TEST_BOOT.boot_id),
            [
                ObservationCount(2, "ble", _ADDRESS),
                ObservationCount(1, "ble", _ADDRESS),
                ObservationCount(1, "classic", _ADDRESS),
            ],
        )
        self.assertFalse(self.wlan.exists())

    def test_name_from_earlier_packet_survives_later_unnamed_and_shortened_reports(
        self,
    ) -> None:
        report = BleReport(
            0, _ADDRESS, 1, 0, -48, b"\x02\x01\x06", BtLocalName("Tag", complete=True)
        )
        with open_bt_database(self.bt) as connection:
            for observed in (
                report,
                BleReport(0, _ADDRESS, 1, 0, -47, b"\x02\x08T"),
                BleReport(0, _ADDRESS, 1, 0, -46, b"\x02\x09\x00"),
            ):
                save_bt_scan(
                    connection, BtScan(0, 1, TEST_BOOT, "success", None, (observed,))
                )
        self.assertEqual(
            list_observation_counts(self.wlan, self.bt, TEST_BOOT.boot_id),
            [ObservationCount(3, "ble", "Tag")],
        )
