from __future__ import annotations

import io
import sqlite3
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

import runtime
from config import BLE_DATABASE_PATH, AppConfig


class RuntimeCommandTests(unittest.TestCase):
    def test_collect_ble_uses_the_ble_database(self) -> None:
        with patch("runtime.BleCollector") as collector:
            self.assertEqual(runtime.main(["collect-ble"]), 0)
            self.assertEqual(collector.call_args.args[0], BLE_DATABASE_PATH)
            collector.return_value.run.assert_called_once_with()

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
