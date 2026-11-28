from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import commands
from config import AppConfig
from model import Observation
from storage.history import summarize
from system.json_file import write_json
from system.status import _format_bytes, _print_status, show_status
from tests.helpers import sample_scan
from wlan.database import READABLE_SCHEMA_VERSIONS, Storage


class ReportingTests(unittest.TestCase):
    def test_storage_sizes_use_iec_units(self) -> None:
        self.assertEqual(_format_bytes(0), "0 B")
        self.assertEqual(_format_bytes(1023), "1023 B")
        self.assertEqual(_format_bytes(1024), "1.0 KiB")
        self.assertEqual(_format_bytes(1536), "1.5 KiB")
        self.assertEqual(_format_bytes(5 * 1024**3), "5.0 GiB")

    def test_scan_output_shows_observations_or_failure(self) -> None:
        for last_scan, expected in (
            (
                {
                    "boot_number": 9,
                    "elapsed_s": 98103,
                    "status": "success",
                    "observations": 12,
                },
                "scan: boot 9, 27:15:03, 12 observations",
            ),
            (
                {"boot_number": 9, "elapsed_s": 98103, "status": "timeout"},
                "scan: boot 9, 27:15:03, 1 failed",
            ),
        ):
            output = io.StringIO()
            with self.subTest(status=last_scan["status"]), redirect_stdout(output):
                _print_status(
                    {
                        "service": "active",
                        "last_scan": last_scan,
                        "log": None,
                        "storage": {"used_bytes": 0, "free_bytes": 0},
                    }
                )
            self.assertEqual(output.getvalue().splitlines()[1], expected)

    def test_status_output_contract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "history.db"
            status = root / "status.json"
            runtime = {"database_path": str(database), "running": False}
            status.write_text(json.dumps(runtime))
            expected = {
                "service": "inactive",
                "last_scan": None,
                "log": None,
                "storage": {"used_bytes": 0, "free_bytes": 123},
            }
            for as_json in (True, False):
                output = io.StringIO()
                with (
                    self.subTest(as_json=as_json),
                    patch(
                        "system.service.service_status",
                        return_value={"ActiveState": expected["service"]},
                    ),
                    patch(
                        "system.status.shutil.disk_usage",
                        return_value=SimpleNamespace(free=123),
                    ),
                    redirect_stdout(output),
                ):
                    result = show_status(
                        AppConfig(database_path=database), status, as_json
                    )
                self.assertEqual(result, 0)
                if as_json:
                    self.assertEqual(
                        output.getvalue(), json.dumps(expected, sort_keys=True) + "\n"
                    )
                else:
                    self.assertEqual(
                        output.getvalue(),
                        "service: inactive\n"
                        "scan: unavailable\n"
                        "log: unavailable\n"
                        "storage: 0 B used, 123 B free\n",
                    )
            self.assertFalse(database.exists())

    def test_status_reports_history_runtime_and_wal_size(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "history.db"
            config = AppConfig(database_path=path)
            status = root / "status.json"
            status.write_text(
                json.dumps(
                    {
                        "database_path": str(path),
                        "last_scan_id": 2,
                        "boot_id": "test-boot",
                        "last_observation_count": 1,
                        "running": False,
                    }
                )
            )
            with Storage(path) as storage:
                storage.save(sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412)))
                storage.save(
                    replace(sample_scan(), status="timeout", error="timed out")
                )
                output = io.StringIO()
                with (
                    patch.object(commands, "CONFIG", config),
                    patch(
                        "system.service.service_status",
                        return_value={"ActiveState": "active"},
                    ),
                    redirect_stdout(output),
                ):
                    self.assertEqual(
                        commands.main(
                            ["status", "--status-path", str(status), "--json"]
                        ),
                        0,
                    )
                payload = json.loads(output.getvalue())
                self.assertEqual(payload["service"], "active")
                self.assertEqual(payload["log"], {"successful": 1, "failed": 1})
                self.assertEqual(payload["last_scan"]["status"], "timeout")
                self.assertEqual(payload["last_scan"]["observations"], 1)
                self.assertGreater(payload["storage"]["used_bytes"], 0)
                self.assertGreater(payload["storage"]["free_bytes"], 0)

    def test_missing_or_invalid_status_does_not_create_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = AppConfig(database_path=root / "nested" / "missing.db")
            for content in (
                None,
                "invalid json",
                "[]",
                '{"database_path": "/other.db"}',
            ):
                status = root / "status.json"
                if content is not None:
                    status.write_text(content)
                output = io.StringIO()
                with (
                    redirect_stdout(output),
                    patch(
                        "system.service.service_status",
                        return_value={"ActiveState": "inactive"},
                    ),
                ):
                    self.assertEqual(show_status(config, status, True), 0)
                payload = json.loads(output.getvalue())
                self.assertIsNone(payload["last_scan"])
                self.assertIsNone(payload["log"])
            self.assertFalse(config.database_path.exists())

    def test_summary_supports_paths_with_uri_characters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "special ?# file.db"
            with Storage(path) as storage:
                storage.save(sample_scan())
            self.assertEqual(
                summarize(path, schema_versions=READABLE_SCHEMA_VERSIONS)[
                    "successful_scans"
                ],
                1,
            )
            self.assertTrue(os.path.exists(path))

    def test_atomic_status_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            write_json(path, {"counter": 1})
            with (
                patch("system.json_file.os.replace", side_effect=OSError("failure")),
                self.assertRaises(OSError),
            ):
                write_json(path, {"counter": 2})
            self.assertEqual(json.loads(path.read_text()), {"counter": 1})
            self.assertEqual(list(path.parent.iterdir()), [path])
