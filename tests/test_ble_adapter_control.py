from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from system.bluetooth import (
    discover_bluetooth,
    prepare_ble_adapter,
    restore_ble_adapter,
)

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
        with patch(
            "system.bluetooth.subprocess.run",
            side_effect=[_result("v b false"), _result(), _result()],
        ) as run:
            prepare_ble_adapter(self.state_path)
            self.assertEqual(
                json.loads(self.state_path.read_text()), {"powered": False}
            )
            restore_ble_adapter(self.state_path)
            self.assertFalse(self.state_path.exists())
            restore_ble_adapter(self.state_path)
            self.assertEqual(
                [call.args[0] for call in run.call_args_list],
                [
                    [*_POWER_COMMAND, "Get", "ss", *_PROPERTY],
                    [*_POWER_COMMAND, "Set", "ssv", *_PROPERTY, "b", "true"],
                    [*_POWER_COMMAND, "Set", "ssv", *_PROPERTY, "b", "false"],
                ],
            )

    def test_powered_adapter_stays_powered(self) -> None:
        with patch(
            "system.bluetooth.subprocess.run", return_value=_result("v b true")
        ) as run:
            prepare_ble_adapter(self.state_path)
            restore_ble_adapter(self.state_path)
            self.assertFalse(self.state_path.exists())
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[0], [*_POWER_COMMAND, "Get", "ss", *_PROPERTY]
            )

    def test_partial_startup_and_failed_restore_keep_recovery_state(self) -> None:
        failure = _result(stderr="Error changing power")
        with (
            patch(
                "system.bluetooth.subprocess.run",
                side_effect=[
                    _result("v b false"),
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

    def test_mixed_discovery_uses_one_client_until_exit(self) -> None:
        dbus = MagicMock()
        adapter = dbus.Interface.return_value
        bus = dbus.SystemBus.return_value
        with patch.dict("sys.modules", {"dbus": dbus}), discover_bluetooth():
            dbus.SystemBus.assert_called_once_with(private=True)
            bus.get_object.assert_called_once_with(
                "org.bluez", "/org/bluez/hci0", introspect=False
            )
            dbus.Dictionary.assert_called_once_with(
                {"Transport": "auto"}, signature="sv"
            )
            adapter.SetDiscoveryFilter.assert_called_once_with(
                dbus.Dictionary.return_value, timeout=5
            )
            adapter.StartDiscovery.assert_called_once_with(timeout=5)
            adapter.StopDiscovery.assert_not_called()
            bus.close.assert_not_called()
        adapter.StopDiscovery.assert_called_once_with(timeout=3)
        bus.close.assert_called_once()

    def test_failed_discovery_start_closes_client(self) -> None:
        dbus = MagicMock(DBusException=RuntimeError)
        adapter = dbus.Interface.return_value
        adapter.StartDiscovery.side_effect = RuntimeError("adapter is not ready")
        with (
            patch.dict("sys.modules", {"dbus": dbus}),
            self.assertRaisesRegex(
                RuntimeError, "cannot start hci0 discovery.*not ready"
            ),
            discover_bluetooth(),
        ):
            self.fail("discovery started")
        adapter.StopDiscovery.assert_not_called()
        dbus.SystemBus.return_value.close.assert_called_once()
