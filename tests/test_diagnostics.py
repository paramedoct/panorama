from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from config import AppConfig
from model import ScanError
from system import diagnostics


class DiagnosticsTests(unittest.TestCase):
    def test_failed_checks_preserve_scan_conditions_and_report_order(self) -> None:
        cases = (
            ("none", True, 0, ["ok: 13 checks passed"]),
            (
                "iw",
                False,
                1,
                [
                    "failed: iw: not found",
                    "failed: active_scan: required tools or device missing",
                    "2 of 11 checks failed",
                ],
            ),
            (
                "device",
                False,
                1,
                [
                    "failed: device: wlan0",
                    "failed: active_scan: required tools or device missing",
                    "2 of 9 checks failed",
                ],
            ),
            (
                "systemctl",
                True,
                1,
                ["failed: systemctl: not found", "1 of 13 checks failed"],
            ),
            (
                "permissions",
                True,
                1,
                [
                    "failed: permissions: effective uid=1000; actual scan checks "
                    "wireless capabilities",
                    "1 of 13 checks failed",
                ],
            ),
            (
                "rfkill",
                True,
                1,
                ["failed: rfkill: radio state", "1 of 13 checks failed"],
            ),
            (
                "storage",
                True,
                1,
                ["failed: storage_write: storage failure", "1 of 13 checks failed"],
            ),
            (
                "connected",
                True,
                1,
                ["failed: scan_only: Connected", "1 of 13 checks failed"],
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = AppConfig(database_path=root / "history.db")
            for failure, scans, exit_code, expected in cases:
                output = io.StringIO()
                with (
                    self.subTest(failure=failure),
                    patch(
                        "system.diagnostics.shutil.which",
                        side_effect=[
                            None if name == failure else "/tool"
                            for name in ("iw", "ip", "systemctl")
                        ],
                    ),
                    patch(
                        "system.diagnostics.os.geteuid",
                        return_value=1000 if failure == "permissions" else 0,
                    ),
                    patch(
                        "system.diagnostics.Path.exists",
                        return_value=failure != "device",
                    ),
                    patch("system.diagnostics.existing_parent", return_value=root),
                    patch(
                        "system.diagnostics._rfkill_status",
                        return_value=(failure != "rfkill", "radio state"),
                    ),
                    patch(
                        "system.diagnostics.summarize",
                        return_value={"available": True},
                    ),
                    patch("system.diagnostics.os.access", return_value=True),
                    patch(
                        "system.diagnostics.os.fsync",
                        side_effect=OSError("storage failure")
                        if failure == "storage"
                        else None,
                    ),
                    patch(
                        "system.diagnostics.run_command",
                        side_effect=[
                            b"Interface wlan0",
                            b"Connected"
                            if failure == "connected"
                            else b"Not connected.\n",
                        ],
                    ) as run,
                    patch("system.diagnostics.IwScanner") as scanner,
                    redirect_stdout(output),
                ):
                    scanner.return_value.scan.return_value = ()
                    self.assertEqual(diagnostics.diagnose(config), exit_code)
                    self.assertEqual(
                        scanner.return_value.prepare.call_count, int(scans)
                    )
                    self.assertEqual(scanner.return_value.scan.call_count, int(scans))
                    self.assertEqual(run.call_count, 2 if scans else 0)
                self.assertEqual(output.getvalue().splitlines(), expected)

    def test_diagnose_actual_scan_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = AppConfig(database_path=Path(directory) / "history.db")
            for failure in (False, True):
                with (
                    self.subTest(failure=failure),
                    patch("system.diagnostics.shutil.which", return_value="/tool"),
                    patch("system.diagnostics.os.geteuid", return_value=0),
                    patch("system.diagnostics.Path.exists", return_value=True),
                    patch(
                        "system.diagnostics._rfkill_status",
                        return_value=(True, "unblocked"),
                    ),
                    patch(
                        "system.diagnostics.summarize",
                        return_value={"available": True},
                    ),
                    patch("system.diagnostics.os.access", return_value=True),
                    patch(
                        "system.diagnostics.run_command",
                        side_effect=[b"Interface wlan0", b"Not connected.\n"],
                    ),
                    patch("system.diagnostics.IwScanner") as scanner,
                    redirect_stdout(io.StringIO()),
                ):
                    if failure:
                        scanner.return_value.scan.side_effect = ScanError(
                            "permission denied"
                        )
                    else:
                        scanner.return_value.scan.return_value = ()
                    self.assertEqual(diagnostics.diagnose(config), int(failure))
                    scanner.return_value.prepare.assert_called_once()
                    scanner.return_value.scan.assert_called_once()
