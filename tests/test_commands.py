from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import commands
from config import (
    BOOT_DATABASE_PATH,
    BT_DATABASE_PATH,
    BT_STATUS_PATH,
    WLAN_STATUS_PATH,
)
from radio.bt.database import open_bt_database, save_bt_scan
from radio.bt.model import BtScan
from radio.wlan.config import WLAN_CONFIG, WlanConfig
from system import service
from tests.helpers import TEST_BOOT


class CommandTests(unittest.TestCase):
    def test_source_configuration_defaults(self) -> None:
        self.assertEqual(WLAN_CONFIG.device, "wlan0")
        self.assertEqual(WLAN_CONFIG.interval_s, 60)
        self.assertEqual(WLAN_CONFIG.timeout_s, 20)
        self.assertEqual(
            WLAN_CONFIG.database_path, Path("/var/lib/panorama/wlan.sqlite3")
        )
        self.assertEqual(BT_DATABASE_PATH, Path("/var/lib/panorama/bt.sqlite3"))
        self.assertEqual(WLAN_STATUS_PATH, Path("/run/panorama/wlan-status.json"))
        self.assertEqual(BT_STATUS_PATH, Path("/run/panorama/bt-status.json"))
        self.assertEqual(BOOT_DATABASE_PATH, Path("/var/lib/panorama/boots.sqlite3"))

    def test_removed_actions_are_not_cli_commands(self) -> None:
        help_text = commands._parser().format_help()
        for action in (
            "validate",
            "restart",
            "collect",
            "prepare-interface",
            "restore-interface",
            "indicate-status",
            "diagnose",
            "history",
        ):
            self.assertNotIn(action, help_text)
        self.assertNotIn("--config", help_text)

    def test_lifecycle_commands_control_all_panorama_services_in_one_call(self) -> None:
        for action in ("start", "stop", "enable", "disable"):
            with (
                self.subTest(action=action),
                patch("system.service.os.geteuid", return_value=0),
                patch(
                    "system.service.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0),
                ) as run,
            ):
                self.assertEqual(commands.main([action]), 0)
                run.assert_called_once_with(
                    [
                        "systemctl",
                        action,
                        "panorama-wlan.service",
                        "panorama-bt.service",
                        "indicator.service",
                        "panorama-boot.service",
                    ],
                    check=False,
                )

    def test_lifecycle_commands_use_sudo_for_non_root_and_preserve_failure(
        self,
    ) -> None:
        with (
            patch("system.service.os.geteuid", return_value=1000),
            patch(
                "system.service.subprocess.run",
                return_value=subprocess.CompletedProcess([], 4),
            ) as run,
        ):
            self.assertEqual(commands.main(["start"]), 4)
            self.assertEqual(
                run.call_args.args[0][:4], ["sudo", "--", "systemctl", "start"]
            )

    def test_backup_uses_source_database_and_returns_transfer_status(self) -> None:
        config = WlanConfig(
            database_path=WlanConfig().database_path.with_name("test.db")
        )
        with (
            patch.object(commands, "WLAN_CONFIG", config),
            patch("commands.send_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup"]), 7)
            backup.assert_called_once_with(config.database_path)
            backup.reset_mock()
            self.assertEqual(commands.main(["backup", "wlan"]), 7)
            backup.assert_called_once_with(config.database_path)
            backup.reset_mock()
            self.assertEqual(commands.main(["backup", "bt"]), 7)
            backup.assert_called_once_with(BT_DATABASE_PATH)

    def test_backup_all_rejects_an_explicit_radio(self) -> None:
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as raised,
        ):
            commands.main(["backup", "bt", "--all"])
        self.assertEqual(raised.exception.code, 2)

    def test_all_backup_uses_all_source_databases_and_returns_transfer_status(
        self,
    ) -> None:
        config = WlanConfig(database_path=Path("/var/lib/panorama/test.db"))
        with (
            patch.object(commands, "WLAN_CONFIG", config),
            patch("commands.send_all_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup", "--all"]), 7)
            backup.assert_called_once_with(
                config.database_path, BT_DATABASE_PATH, BOOT_DATABASE_PATH
            )

    def test_log_uses_current_kernel_boot_and_both_databases(self) -> None:
        output = io.StringIO()
        with (
            patch("commands.read_boot_id", return_value="kernel-boot"),
            patch("commands.list_observation_counts", return_value=[]) as history,
            redirect_stdout(output),
        ):
            self.assertEqual(commands.main(["log"]), 0)
            history.assert_called_once_with(
                WLAN_CONFIG.database_path, BT_DATABASE_PATH, "kernel-boot"
            )
        self.assertEqual(output.getvalue(), "No observations for the current boot.\n")

    def test_log_rejects_previous_radio_subcommands(self) -> None:
        for target in ("wlan", "bt", "ble", "bluetooth"):
            with (
                self.subTest(target=target),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                commands.main(["log", target])
            self.assertEqual(raised.exception.code, 2)

    def test_status_selects_wlan(self) -> None:
        with patch("commands.show_wlan_status", return_value=0) as status:
            self.assertEqual(commands.main(["status", "wlan"]), 0)
            status.assert_called_once_with(
                WLAN_CONFIG.database_path, WLAN_STATUS_PATH, False
            )

    def test_status_selects_bt_service_and_runtime_file(self) -> None:
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "system.service.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 0, "ActiveState=active\n", ""
                ),
            ) as run,
            redirect_stdout(output),
        ):
            status = Path(directory) / "bt-status.json"
            database = status.with_name("bt.sqlite3")
            with open_bt_database(database) as connection:
                scan_id = save_bt_scan(
                    connection, BtScan(500, 600, TEST_BOOT, "success", None, ())
                )
            status.write_text(
                json.dumps(
                    {
                        "database_path": str(database),
                        "boot_id": TEST_BOOT.boot_id,
                        "last_scan_id": scan_id,
                        "last_scan_elapsed_s": 600,
                        "last_scan_status": "success",
                        "last_observation_count": 0,
                    }
                )
            )
            with patch.object(commands, "BT_DATABASE_PATH", database):
                self.assertEqual(
                    commands.main(
                        ["status", "bt", "--status-path", str(status), "--json"]
                    ),
                    0,
                )
        self.assertEqual(
            run.call_args.args[0][:3], ["systemctl", "show", "panorama-bt.service"]
        )
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "service": "active",
                "last_scan": {
                    "boot_id": TEST_BOOT.boot_id,
                    "boot_number": 1,
                    "elapsed_s": 600,
                    "status": "success",
                    "observations": 0,
                },
                "last_error": None,
            },
        )

    def test_service_status_unavailable_and_properties(self) -> None:
        with patch(
            "system.service.subprocess.run", side_effect=FileNotFoundError("missing")
        ):
            self.assertIn("error", service.service_status(service.WLAN_SERVICE_NAME))
        with patch(
            "system.service.subprocess.run",
            return_value=subprocess.CompletedProcess(
                [], 0, "ActiveState=active\nUnitFileState=enabled\n", ""
            ),
        ):
            self.assertEqual(
                service.service_status(service.WLAN_SERVICE_NAME),
                {"ActiveState": "active", "UnitFileState": "enabled"},
            )
