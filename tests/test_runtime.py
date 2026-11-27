from __future__ import annotations

import io
import json
import socket
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import runtime
from config import BLE_DATABASE_PATH, BLE_STATUS_PATH, AppConfig
from model import ScanError
from system.service import notify_ready


class RuntimeCommandTests(unittest.TestCase):
    def test_ble_adapter_hooks(self) -> None:
        with (
            patch("runtime.prepare_ble_adapter") as prepare,
            patch("runtime.restore_ble_adapter") as restore,
        ):
            self.assertEqual(runtime.main(["prepare-ble-adapter"]), 0)
            self.assertEqual(runtime.main(["restore-ble-adapter"]), 0)
            prepare.assert_called_once_with()
            restore.assert_called_once_with()

    def test_ble_preparation_failure_updates_status(self) -> None:
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "runtime.prepare_ble_adapter", side_effect=RuntimeError("adapter busy")
            ),
            redirect_stderr(output),
        ):
            status_path = Path(directory) / "ble-status.json"
            with patch("runtime.BLE_STATUS_PATH", status_path):
                self.assertEqual(runtime.main(["prepare-ble-adapter"]), 1)
            status = json.loads(status_path.read_text())
            self.assertFalse(status["running"])
            self.assertEqual(status["last_error"], "adapter busy")
        self.assertIn("adapter busy", output.getvalue())

    def test_collect_ble_uses_the_ble_database(self) -> None:
        with patch("runtime.BleCollector") as collector:
            self.assertEqual(runtime.main(["collect-ble"]), 0)
            self.assertEqual(collector.call_args.args[0], BLE_DATABASE_PATH)
            self.assertEqual(collector.call_args.kwargs["status_path"], BLE_STATUS_PATH)
            collector.return_value.run.assert_called_once_with(ready=notify_ready)

    def test_collect_ble_reports_busy_adapter_as_startup_failure(self) -> None:
        error = "hci0 is in use by BlueZ or another process"
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("runtime.notify_ready") as ready,
            patch(
                "collection.ble_collector.open_ble_scanner",
                side_effect=ScanError(error),
            ),
            redirect_stderr(output),
        ):
            status_path = Path(directory) / "ble-status.json"
            self.assertEqual(
                runtime.main(["collect-ble", "--status-path", str(status_path)]), 1
            )
            self.assertIn(error, output.getvalue())
            ready.assert_not_called()
            state = json.loads(status_path.read_text())
            self.assertFalse(state["running"])
            self.assertEqual(state["last_error"], error)
            self.assertIsNone(state["last_scan_id"])

    def test_notify_ready_sends_systemd_datagram(self) -> None:
        for address, destination in (
            ("/run/notify", "/run/notify"),
            ("@notify", "\0notify"),
        ):
            with (
                self.subTest(address=address),
                patch.dict("os.environ", NOTIFY_SOCKET=address),
                patch("system.service.socket.socket") as open_socket,
            ):
                notify_ready()
                open_socket.assert_called_once_with(socket.AF_UNIX, socket.SOCK_DGRAM)
                channel = open_socket.return_value.__enter__.return_value
                channel.sendto.assert_called_once_with(b"READY=1", destination)

    def test_interface_hooks_use_source_configuration(self) -> None:
        with (
            patch.object(runtime, "CONFIG", AppConfig(device="wlan1")),
            patch("runtime.prepare_interface") as prepare,
            patch("runtime.restore_interface") as restore,
        ):
            self.assertEqual(runtime.main(["prepare-interface"]), 0)
            prepare.assert_called_once_with("wlan1")
            self.assertEqual(runtime.main(["restore-interface"]), 0)
            restore.assert_called_once_with()

    def test_collect_storage_failure_returns_nonzero(self) -> None:
        output = io.StringIO()
        with (
            patch.object(runtime, "CONFIG", AppConfig()),
            patch("runtime.Collector") as collector,
            redirect_stderr(output),
        ):
            collector.return_value.run.side_effect = sqlite3.OperationalError(
                "disk full"
            )
            self.assertEqual(runtime.main(["collect"]), 1)
        self.assertIn("disk full", output.getvalue())
