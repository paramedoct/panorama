from __future__ import annotations

import io
import sqlite3
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import commands
from config import AppConfig
from system import service


class CommandTests(unittest.TestCase):
    def test_validate_and_invalid_configuration_exit_codes(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            result = commands.main(
                ["validate", "--config", "config/survey-802.11.example.toml"]
            )
        self.assertEqual(result, 0)
        self.assertIn("interval=60s", output.getvalue())
        with redirect_stderr(output):
            result = commands.main(["validate", "--config", "/missing.toml"])
        self.assertEqual(result, 1)

    def test_service_actions_are_not_cli_commands(self) -> None:
        help_text = commands._parser().format_help()
        for action in ("start", "stop", "restart", "enable", "disable"):
            self.assertNotIn(action, help_text)

    def test_interface_hooks_and_restore_without_configuration(self) -> None:
        with (
            patch(
                "commands.load_config", return_value=AppConfig(device="wlan1")
            ) as load,
            patch("commands.prepare_interface") as prepare,
            patch("commands.restore_interface") as restore,
        ):
            self.assertEqual(commands.main(["prepare-interface"]), 0)
            prepare.assert_called_once_with("wlan1")
            load.reset_mock()
            self.assertEqual(commands.main(["restore-interface"]), 0)
            load.assert_not_called()
            restore.assert_called_once_with()

    def test_backup_uses_configured_database_and_returns_transfer_status(self) -> None:
        with (
            patch("commands.load_config", return_value=AppConfig()) as load,
            patch("commands.send_backup", return_value=7) as backup,
        ):
            self.assertEqual(commands.main(["backup", "--config", "/custom.toml"]), 7)
            self.assertEqual(str(load.call_args.args[0]), "/custom.toml")
            backup.assert_called_once_with(AppConfig().database_path, layout="single")

    def test_collect_storage_failure_returns_nonzero(self) -> None:
        output = io.StringIO()
        with (
            patch("commands.load_config", return_value=AppConfig()),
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
