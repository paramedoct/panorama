from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import commands
from model import BleReport, BleScan
from storage.ble_database import open_ble_database, save_ble_scan

_ADDRESS = "AA:BB:CC:DD:EE:FF"


class BleHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "ble.sqlite3"
        self.enterContext(patch.object(commands, "BLE_DATABASE_PATH", self.database))

    def _seed(self) -> None:
        with open_ble_database(self.database) as connection:
            older = datetime(2026, 1, 1, tzinfo=UTC)
            recent = datetime(2026, 1, 2, tzinfo=UTC)
            newest = datetime(2026, 1, 3, tzinfo=UTC)
            for date, reports in (
                (older, (BleReport(0, _ADDRESS, older, 0, -60, b"\x04\x09Old"),)),
                (
                    recent,
                    (
                        BleReport(
                            0, _ADDRESS, recent, 0, -43, b"\x02\x08A\x06\x09Alpha"
                        ),
                        BleReport(1, _ADDRESS, recent, 0, -14, b"\x06\x09Bad"),
                    ),
                ),
                (
                    newest,
                    (
                        BleReport(
                            0, "11:22:33:44:55:66", newest, 0, None, b"\x04\x08Tag"
                        ),
                    ),
                ),
            ):
                save_ble_scan(
                    connection,
                    BleScan(
                        date.isoformat(), date.isoformat(), "success", None, reports
                    ),
                )

    def _log(self, *arguments: str) -> str:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(commands.main(["log", "ble", *arguments]), 0)
        return output.getvalue()

    def test_list_shows_recent_devices_by_address_type_with_names_and_counts(
        self,
    ) -> None:
        self._seed()
        _, first, second, third = self._log().splitlines()
        self.assertIn("2026-01-03", first)
        self.assertEqual(first.split()[2:], ["1", "11:22:33:44:55:66", "public", "Tag"])
        self.assertEqual(second.split()[2:], ["2", _ADDRESS, "public", "Alpha"])
        self.assertEqual(third.split()[2:], ["1", _ADDRESS, "random"])

    def test_detail_filters_by_both_fields_and_shows_rssi_and_raw_hex(self) -> None:
        self._seed()
        _, first, second = self._log(
            "--address", _ADDRESS.lower(), "--address-type", "public"
        ).splitlines()
        self.assertIn("2026-01-02", first)
        self.assertEqual(first.split()[2:], ["2", "-43", "0208410609416c706861"])
        self.assertEqual(second.split()[2:], ["1", "-60", "04094f6c64"])
        self.assertIn("-14", self._log("--address", _ADDRESS, "--address-type", "1"))

    def test_both_filters_are_required_and_validated(self) -> None:
        for options, error in (
            (["--address", _ADDRESS], "together"),
            (["--address-type", "random"], "together"),
            (["--address-type", "256"], "0 to 255"),
            (["--address", "invalid"], "expected a Bluetooth address"),
        ):
            output = io.StringIO()
            with (
                self.subTest(options=options),
                redirect_stderr(output),
                self.assertRaises(SystemExit) as raised,
            ):
                commands.main(["log", "ble", *options])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn(error, output.getvalue())

    def test_missing_history_is_empty_and_does_not_create_database(self) -> None:
        self.assertEqual(self._log(), "No BLE devices observed.\n")
        self.assertEqual(
            self._log("--address", _ADDRESS, "--address-type", "public"),
            "No BLE observations found.\n",
        )
        self.assertFalse(self.database.exists())
