from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import runtime
from model import Boot
from storage.boots import register_boot


class BootRegistryTests(unittest.TestCase):
    def test_concurrent_registration_and_next_boot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "boots.sqlite3"
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = [pool.submit(register_boot, path, "first") for _ in range(8)]
                self.assertEqual(
                    [item.result() for item in results], [Boot("first", 1)] * 8
                )
            self.assertEqual(register_boot(path, "second"), Boot("second", 2))
            self.assertEqual(register_boot(path, "first"), Boot("first", 1))
            self.assertEqual(register_boot(path, "third"), Boot("third", 3))

    def test_boot_command_registers_without_either_collector(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("runtime.read_boot_id", return_value="standalone"),
            patch("runtime.Collector") as wlan,
            patch("runtime.BtCollector") as bluetooth,
        ):
            path = Path(directory) / "boots.sqlite3"
            with patch("runtime.BOOT_DATABASE_PATH", path):
                self.assertEqual(runtime.main(["register-boot"]), 0)
            self.assertEqual(register_boot(path, "next"), Boot("next", 2))
            wlan.assert_not_called()
            bluetooth.assert_not_called()
