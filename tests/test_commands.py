from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import commands
from config import BLE_DATABASE_PATH, CONFIG, AppConfig
from system import service


class CommandTests(unittest.TestCase):
    def test_source_configuration_defaults(self) -> None:
        self.assertEqual(CONFIG.device, "wlan0")
        self.assertEqual(CONFIG.interval_s, 60)
        self.assertEqual(CONFIG.timeout_s, 20)
        self.assertEqual(
            CONFIG.database_path, Path("/var/lib/survey-802.11/db.sqlite3")
        )
        self.assertEqual(CONFIG.database_layout, "single")

    def test_removed_actions_are_not_cli_commands(self) -> None:
        help_text = commands._parser().format_help()
        for action in (
            "validate",
            "start",
            "stop",
            "restart",
            "enable",
            "disable",
            "collect",
            "prepare-interface",
            "restore-interface",
            "indicate-status",
            "diagnose",
            "history",
        ):
            self.assertNotIn(action, help_text)
        self.assertNotIn("--config", help_text)

    def test_backup_uses_source_database_and_returns_transfer_status(self) -> None:
        config = AppConfig(database_path=AppConfig().database_path.with_name("test.db"))
        with (
            patch.object(commands, "CONFIG", config),
            patch("commands.send_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup"]), 7)
            backup.assert_called_once_with(config.database_path, layout="single")

    def test_all_backup_uses_both_source_databases_and_returns_transfer_status(
        self,
    ) -> None:
        config = AppConfig(
            database_path=Path("/var/lib/survey-802.11/monthly"),
            database_layout="monthly",
        )
        with (
            patch.object(commands, "CONFIG", config),
            patch("commands.send_all_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup", "--all"]), 7)
            backup.assert_called_once_with(
                config.database_path, BLE_DATABASE_PATH, layout="monthly"
            )

    def test_service_status_unavailable_and_properties(self) -> None:
        with patch(
            "system.service.subprocess.run", side_effect=FileNotFoundError("missing")
        ):
            self.assertIn("error", service.service_status())
        with patch(
            "system.service.subprocess.run",
            return_value=subprocess.CompletedProcess(
                [], 0, "ActiveState=active\nUnitFileState=enabled\n", ""
            ),
        ):
            self.assertEqual(
                service.service_status(),
                {"ActiveState": "active", "UnitFileState": "enabled"},
            )
