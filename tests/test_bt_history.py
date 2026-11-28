from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import commands
from model import BleReport, Boot, BtLocalName, BtScan, ClassicReport
from storage.bt_database import open_bt_database, save_bt_scan
from tests.helpers import TEST_BOOT

_ADDRESS = "AA:BB:CC:DD:EE:FF"


class BtHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "bt.sqlite3"
        self.enterContext(patch.object(commands, "BT_DATABASE_PATH", self.database))

    def _seed(self) -> None:
        with open_bt_database(self.database) as connection:
            older = 3600
            recent = 2
            newest = 3
            second = Boot("second", 2)
            for boot, at, reports in (
                (
                    TEST_BOOT,
                    older,
                    (BleReport(0, _ADDRESS, older, 0, -60, b"\x04\x09Old"),),
                ),
                (
                    second,
                    recent,
                    (
                        BleReport(
                            0, _ADDRESS, recent, 0, -43, b"\x02\x08A\x06\x09Alpha"
                        ),
                        BleReport(1, _ADDRESS, recent, 0, -14, b"\x06\x09Bad"),
                    ),
                ),
                (
                    second,
                    newest,
                    (
                        BleReport(
                            0, "11:22:33:44:55:66", newest, 0, None, b"\x04\x08Tag"
                        ),
                    ),
                ),
            ):
                save_bt_scan(
                    connection,
                    BtScan(at, at, boot, "success", None, reports),
                )

    def _log(self, *arguments: str) -> str:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(commands.main(["log", "bt", *arguments]), 0)
        return output.getvalue()

    def test_combined_history_distinguishes_classic_and_ble_at_same_address(
        self,
    ) -> None:
        self._seed()
        at = 4
        with open_bt_database(self.database) as connection:
            save_bt_scan(
                connection,
                BtScan(
                    at,
                    at,
                    Boot("second", 2),
                    "success",
                    None,
                    (),
                    (ClassicReport(_ADDRESS, at, -60, b"\x02\x09S"),),
                    ((_ADDRESS, BtLocalName("Classic Speaker", complete=True)),),
                ),
            )
        header, classic, _, public, random = self._log().splitlines()
        self.assertIn("TRANSPORT", header)
        self.assertEqual(
            classic.split()[2:], ["1", _ADDRESS, "classic", "-", "Classic", "Speaker"]
        )
        self.assertEqual(public.split()[2:], ["2", _ADDRESS, "ble", "public", "Alpha"])
        self.assertEqual(random.split()[2:], ["1", _ADDRESS, "ble", "random"])
        _, classic_detail, public_detail, random_detail, _ = self._log(
            "--address", _ADDRESS
        ).splitlines()
        self.assertEqual(
            classic_detail.split()[2:], ["4", "classic", "-", "-60", "020953"]
        )
        self.assertEqual(public_detail.split()[2:6], ["2", "ble", "public", "-43"])
        self.assertEqual(random_detail.split()[2:6], ["2", "ble", "random", "-14"])
        self.assertNotIn(
            "classic", self._log("--address", _ADDRESS, "--address-type", "public")
        )

    def test_list_shows_recent_devices_by_address_type_with_names_and_counts(
        self,
    ) -> None:
        self._seed()
        _, first, second, third = self._log().splitlines()
        self.assertEqual(first.split()[:2], ["2", "00:00:03"])
        self.assertEqual(
            first.split()[2:], ["1", "11:22:33:44:55:66", "ble", "public", "Tag"]
        )
        self.assertEqual(second.split()[2:], ["2", _ADDRESS, "ble", "public", "Alpha"])
        self.assertEqual(third.split()[2:], ["1", _ADDRESS, "ble", "random"])

    def test_detail_filters_by_both_fields_and_shows_rssi_and_raw_hex(self) -> None:
        self._seed()
        _, first, second = self._log(
            "--address", _ADDRESS.lower(), "--address-type", "public"
        ).splitlines()
        self.assertEqual(first.split()[:2], ["2", "00:00:02"])
        self.assertEqual(second.split()[:2], ["1", "01:00:00"])
        self.assertEqual(
            first.split()[2:], ["2", "ble", "public", "-43", "0208410609416c706861"]
        )
        self.assertEqual(
            second.split()[2:], ["1", "ble", "public", "-60", "04094f6c64"]
        )
        self.assertIn("-14", self._log("--address", _ADDRESS, "--address-type", "1"))

    def test_name_from_earlier_packet_survives_later_unnamed_and_shortened_reports(
        self,
    ) -> None:
        at = 1
        report = BleReport(
            0, _ADDRESS, at, 0, -48, b"\x02\x01\x06", BtLocalName("Tag", complete=True)
        )
        with open_bt_database(self.database) as connection:
            for observed in (
                report,
                BleReport(0, _ADDRESS, at, 0, -47, b"\x02\x08T"),
                BleReport(0, _ADDRESS, at, 0, -46, b"\x02\x09\x00"),
            ):
                save_bt_scan(
                    connection,
                    BtScan(at, at, TEST_BOOT, "success", None, (observed,)),
                )
        self.assertEqual(
            self._log().splitlines()[1].split()[2:],
            ["3", _ADDRESS, "ble", "public", "Tag"],
        )
        self.assertIn(
            "020106", self._log("--address", _ADDRESS, "--address-type", "public")
        )

    def test_address_type_requires_a_valid_address(self) -> None:
        for options, error in (
            (["--address-type", "random"], "--address-type requires --address"),
            (["--address-type", "256"], "0 to 255"),
            (["--address", "invalid"], "expected a Bluetooth address"),
        ):
            output = io.StringIO()
            with (
                self.subTest(options=options),
                redirect_stderr(output),
                self.assertRaises(SystemExit) as raised,
            ):
                commands.main(["log", "bt", *options])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn(error, output.getvalue())

    def test_missing_history_is_empty_and_does_not_create_database(self) -> None:
        self.assertEqual(self._log(), "No Bluetooth devices observed.\n")
        self.assertEqual(
            self._log("--address", _ADDRESS),
            "No Bluetooth observations found.\n",
        )
        self.assertFalse(self.database.exists())
