from __future__ import annotations

import io
import sqlite3
import subprocess
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import commands
from config import CONFIG, AppConfig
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
        for action in ("validate", "start", "stop", "restart", "enable", "disable"):
            self.assertNotIn(action, help_text)
        self.assertNotIn("--config", help_text)

    def test_interface_hooks_use_source_configuration(self) -> None:
        with (
            patch.object(commands, "CONFIG", AppConfig(device="wlan1")),
            patch("commands.prepare_interface") as prepare,
            patch("commands.restore_interface") as restore,
        ):
            self.assertEqual(commands.main(["prepare-interface"]), 0)
            prepare.assert_called_once_with("wlan1")
            self.assertEqual(commands.main(["restore-interface"]), 0)
            restore.assert_called_once_with()

    def test_backup_uses_source_database_and_returns_transfer_status(self) -> None:
        config = AppConfig(database_path=AppConfig().database_path.with_name("test.db"))
        with (
            patch.object(commands, "CONFIG", config),
            patch("commands.send_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup"]), 7)
            backup.assert_called_once_with(config.database_path, layout="single")

    def test_collect_storage_failure_returns_nonzero(self) -> None:
        output = io.StringIO()
        with (
            patch.object(commands, "CONFIG", AppConfig()),
            patch("commands.Collector") as collector,
            redirect_stderr(output),
        ):
            collector.return_value.run.side_effect = sqlite3.OperationalError(
                "disk full"
            )
            self.assertEqual(commands.main(["collect"]), 1)
        self.assertIn("disk full", output.getvalue())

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
