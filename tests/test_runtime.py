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
from config import BT_DATABASE_PATH, BT_STATUS_PATH, WLAN_STATUS_PATH
from model import ScanError
from radio.wlan.config import WlanConfig
from system.service import notify_ready


class RuntimeCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("runtime.BOOT_DATABASE_PATH", root / "boots.sqlite3"))

    def test_bt_adapter_hooks(self) -> None:
        with (
            patch("runtime.prepare_bt_adapter") as prepare,
            patch("runtime.restore_bt_adapter") as restore,
        ):
            self.assertEqual(runtime.main(["prepare-bt-adapter"]), 0)
            self.assertEqual(runtime.main(["restore-bt-adapter"]), 0)
            prepare.assert_called_once_with()
            restore.assert_called_once_with()

    def test_bt_preparation_failure_updates_status(self) -> None:
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "runtime.prepare_bt_adapter", side_effect=RuntimeError("adapter busy")
            ),
            redirect_stderr(output),
        ):
            status_path = Path(directory) / "bt-status.json"
            with patch("runtime.BT_STATUS_PATH", status_path):
                self.assertEqual(runtime.main(["prepare-bt-adapter"]), 1)
            status = json.loads(status_path.read_text())
            self.assertFalse(status["running"])
            self.assertEqual(status["last_error"], "adapter busy")
        self.assertIn("adapter busy", output.getvalue())

    def test_collect_bt_uses_the_bt_database(self) -> None:
        with patch("runtime.BtCollector") as collector:
            self.assertEqual(runtime.main(["collect-bt"]), 0)
            self.assertEqual(collector.call_args.args[0], BT_DATABASE_PATH)
            self.assertEqual(collector.call_args.kwargs["status_path"], BT_STATUS_PATH)
            collector.return_value.run.assert_called_once_with(ready=notify_ready)

    def test_indicator_selects_both_radio_status_files(self) -> None:
        with patch("runtime.indicate") as indicate:
            self.assertEqual(runtime.main(["indicate-status"]), 0)
            self.assertEqual(
                indicate.call_args.args[:2], (WLAN_STATUS_PATH, BT_STATUS_PATH)
            )
            self.assertEqual(
                runtime.main(
                    [
                        "indicate-status",
                        "--status-path",
                        "custom-wlan.json",
                        "--bt-status-path",
                        "custom-bt.json",
                    ]
                ),
                0,
            )
            self.assertEqual(
                indicate.call_args.args[:2],
                (Path("custom-wlan.json"), Path("custom-bt.json")),
            )

    def test_collect_bt_reports_discovery_startup_failure(self) -> None:
        error = "cannot start hci0 discovery through BlueZ: adapter is not ready"
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("runtime.notify_ready") as ready,
            patch(
                "radio.bt.collector.open_bt_scanner",
                side_effect=ScanError(error),
            ),
            redirect_stderr(output),
        ):
            status_path = Path(directory) / "bt-status.json"
            self.assertEqual(
                runtime.main(["collect-bt", "--status-path", str(status_path)]), 1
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
            patch.object(runtime, "WLAN_CONFIG", WlanConfig(device="wlan1")),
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
            patch.object(runtime, "WLAN_CONFIG", WlanConfig()),
            patch("runtime.Collector") as collector,
            redirect_stderr(output),
        ):
            collector.return_value.run.side_effect = sqlite3.OperationalError(
                "disk full"
            )
            self.assertEqual(runtime.main(["collect"]), 1)
        self.assertIn("disk full", output.getvalue())
