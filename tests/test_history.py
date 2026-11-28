from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from commands import main
from config import AppConfig
from model import Boot, Observation, ScanStatus
from storage.database import Storage
from storage.history import list_ssids, summarize
from tests.helpers import TEST_BOOT, sample_scan


class HistoryTests(unittest.TestCase):
    def test_summary_orders_by_boot_and_elapsed_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history"
            self.assertEqual(summarize(path), {"available": False})
            self.assertFalse(path.exists())
            second = Boot("second", 2)
            with Storage(path) as store:
                empty = summarize(path)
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
            summary = summarize(path)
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

    def test_names_merge_across_addresses_and_boots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history"
            alpha = Observation("aa:bb:cc:dd:ee:ff", 2412, b"alpha", "alpha")
            beta = replace(
                alpha,
                bssid="11:22:33:44:55:66",
                ssid_bytes=b"beta",
                ssid_display="beta",
            )
            second = Boot("second", 2)
            with Storage(path) as store:
                for boot, at, observations in (
                    (TEST_BOOT, 150, (alpha, replace(alpha, frequency_mhz=5180), beta)),
                    (TEST_BOOT, 151, (alpha,)),
                    (second, 1, (replace(alpha, bssid="00:11:22:33:44:55"),)),
                    (second, 2, (beta,)),
                    (second, 3, ()),
                ):
                    store.save(
                        replace(
                            sample_scan(*observations),
                            boot=boot,
                            started_elapsed_s=at,
                            finished_elapsed_s=at + 1,
                        )
                    )
            rows = list_ssids(path)
            self.assertEqual([row.ssid_bytes for row in rows], [b"beta", b"alpha"])
            self.assertEqual([row.detection_count for row in rows], [2, 3])
            self.assertEqual(
                [(row.boot_number, row.elapsed_s) for row in rows], [(2, 2), (2, 1)]
            )

    def test_raw_names_remain_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            base = Observation("aa:bb:cc:dd:ee:ff", 2412)
            with Storage(path) as store:
                for raw in (b"\xff", b"\xfe", b"", None, b"z"):
                    store.save(sample_scan(replace(base, ssid_bytes=raw)))
                store.save(
                    replace(
                        sample_scan(replace(base, ssid_bytes=b"z")), started_elapsed_s=1
                    )
                )
            rows = list_ssids(path)
            self.assertEqual(
                [row.ssid_bytes for row in rows], [b"z", None, b"", b"\xfe", b"\xff"]
            )
            self.assertEqual(rows[0].elapsed_s, 1)
            self.assertEqual([row.detection_count for row in rows], [2, 1, 1, 1, 1])

    def test_all_names_are_returned_and_empty_collection_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path) as store:
                self.assertEqual(list_ssids(path), [])
                for index in range(101):
                    store.save(
                        sample_scan(
                            Observation("aa:bb:cc:dd:ee:ff", 2412, str(index).encode())
                        )
                    )
            self.assertEqual(len(list_ssids(path)), 101)

    def test_terminal_output_is_readable_and_escapes_controls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path) as store:
                for raw in (b"Cafe",) * 12 + (b"line\n\x1b[31m", b"\xff", b"", None):
                    store.save(sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412, raw)))
            output = io.StringIO()
            with (
                patch("commands.CONFIG", AppConfig(database_path=path)),
                redirect_stdout(output),
            ):
                self.assertEqual(main(["log"]), 0)
            lines = output.getvalue().splitlines()
            self.assertEqual(len(lines), 6)
            self.assertIn("ELAPSED", lines[0])
            self.assertIn("COUNT", lines[0])
            self.assertIn("SSID", lines[0])
            self.assertTrue(all("00:00:00" in line for line in lines[1:]))
            self.assertTrue(any(line.endswith("  Cafe") for line in lines))
            for line in lines[1:]:
                self.assertEqual(
                    line.split()[2], "12" if line.endswith("  Cafe") else "1"
                )
            self.assertNotIn('"Cafe"', output.getvalue())
            self.assertIn(r"line\n\x1b[31m", output.getvalue())
            self.assertIn("<hex:ff>", output.getvalue())
            self.assertIn("<hidden>", output.getvalue())
            self.assertIn("<unknown>", output.getvalue())
            self.assertNotIn("\x1b", output.getvalue())

    def test_empty_terminal_output_and_old_options_are_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path):
                pass
            output = io.StringIO()
            with (
                patch("commands.CONFIG", AppConfig(database_path=path)),
                redirect_stdout(output),
            ):
                self.assertEqual(main(["log"]), 0)
            self.assertEqual(output.getvalue(), "No SSIDs observed.\n")
        for option in ("--limit", "--bssid", "--scan-id", "--before-id"):
            with (
                self.subTest(option=option),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as stopped,
            ):
                main(["log", option, "1"])
            self.assertEqual(stopped.exception.code, 2)
