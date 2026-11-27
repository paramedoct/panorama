from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from system.bluetooth import prepare_ble_adapter, restore_ble_adapter

_POWER_COMMAND = [
    "busctl",
    "--system",
    "--auto-start=no",
    "call",
    "org.bluez",
    "/org/bluez/hci0",
    "org.freedesktop.DBus.Properties",
]
_PROPERTY = ["org.bluez.Adapter1", "Powered"]


def _result(stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], int(bool(stderr)), stdout, stderr)


class BleAdapterControlTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state_path = Path(directory) / "ble-adapter-state.json"

    def test_restore_original_power_after_stop(self) -> None:
        for powered in ("true", "false"):
            with (
                self.subTest(powered=powered),
                patch(
                    "system.bluetooth.subprocess.run",
                    side_effect=[
                        _result("b true"),
                        _result(f"v b {powered}"),
                        _result(),
                        _result(),
                    ],
                ) as run,
            ):
                prepare_ble_adapter(self.state_path)
                self.assertEqual(
                    json.loads(self.state_path.read_text()),
                    {"powered": powered == "true"},
                )
                restore_ble_adapter(self.state_path)
                self.assertFalse(self.state_path.exists())
                restore_ble_adapter(self.state_path)
                self.assertEqual(
                    [call.args[0] for call in run.call_args_list[1:]],
                    [
                        [*_POWER_COMMAND, "Get", "ss", *_PROPERTY],
                        [*_POWER_COMMAND, "Set", "ssv", *_PROPERTY, "b", "false"],
                        [*_POWER_COMMAND, "Set", "ssv", *_PROPERTY, "b", powered],
                    ],
                )

    def test_inactive_bluez_is_left_inactive(self) -> None:
        with patch(
            "system.bluetooth.subprocess.run", return_value=_result("b false")
        ) as run:
            prepare_ble_adapter(self.state_path)
            restore_ble_adapter(self.state_path)
            self.assertFalse(self.state_path.exists())
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[0][-3:], ["NameHasOwner", "s", "org.bluez"]
            )

    def test_partial_startup_and_failed_restore_keep_recovery_state(self) -> None:
        failure = _result(stderr="Error changing power")
        with (
            patch(
                "system.bluetooth.subprocess.run",
                side_effect=[
                    _result("b true"),
                    _result("v b true"),
                    failure,
                    failure,
                    _result(),
                ],
            ),
            patch(
                "system.bluetooth.time.monotonic",
                side_effect=[0, 0, 0, 0, 6, 0, 0, 6, 0, 0],
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "cannot set hci0 power"):
                prepare_ble_adapter(self.state_path)
            self.assertTrue(self.state_path.exists())
            with self.assertRaisesRegex(RuntimeError, "cannot set hci0 power"):
                restore_ble_adapter(self.state_path)
            self.assertTrue(self.state_path.exists())
            restore_ble_adapter(self.state_path)
            self.assertFalse(self.state_path.exists())

    def test_restore_waits_for_bluez_to_register_the_adapter(self) -> None:
        self.state_path.write_text('{"powered": false}', encoding="utf-8")
        with (
            patch(
                "system.bluetooth.subprocess.run",
                side_effect=[
                    _result(stderr="Unknown object"),
                    _result(stderr="Busy"),
                    _result(),
                ],
            ) as run,
            patch("system.bluetooth.time.sleep"),
        ):
            restore_ble_adapter(self.state_path)
            self.assertEqual(run.call_count, 3)
        self.assertFalse(self.state_path.exists())
