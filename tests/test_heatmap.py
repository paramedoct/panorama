from __future__ import annotations

import io
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import commands
from config import AppConfig
from heatmap import open_heatmap, write_heatmap
from model import BleReport, Boot, BtScan, ClassicReport, Observation
from storage.boots import register_boot
from storage.bt_database import open_bt_database, save_bt_scan
from storage.database import Storage
from storage.heatmap import read_signal_bins
from tests.helpers import sample_scan

_ADDRESS = "AA:BB:CC:DD:EE:FF"


class HeatmapTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wlan = root / "wlan.sqlite3"
        self.bt = root / "bt.sqlite3"
        self.registry = root / "boots.sqlite3"
        self.output = root / "heatmap.png"

    def test_shared_boots_include_empty_slots_and_filter_the_oldest_boot(self) -> None:
        old, shared, empty, newest = (
            register_boot(self.registry, boot)
            for boot in ("old", "shared", "empty", "newest")
        )
        with Storage(self.wlan) as wlan:
            for boot in (old, shared, newest):
                wlan.save(
                    replace(
                        sample_scan(
                            Observation(_ADDRESS.lower(), 2412, signal_dbm=-65.1),
                            Observation(_ADDRESS.lower(), 5180),
                        ),
                        boot=boot,
                    )
                )
        with open_bt_database(self.bt) as connection:
            for boot in (old, shared):
                save_bt_scan(
                    connection,
                    BtScan(
                        0,
                        1,
                        boot,
                        "success",
                        None,
                        (
                            BleReport(0, _ADDRESS, 1, 0, -65, b""),
                            BleReport(1, _ADDRESS, 1, 0, None, b""),
                        ),
                        (ClassicReport(_ADDRESS, 0, -74, b""),),
                    ),
                )
        boots, panels = read_signal_bins(self.wlan, self.bt, self.registry, limit=3)
        self.assertEqual(boots, [shared, empty, newest])
        self.assertEqual(
            panels,
            (
                Counter({(2, -70): 1, (4, -70): 1}),
                Counter({(2, -65): 1}),
                Counter({(2, -75): 1}),
            ),
        )

    def test_single_radio_snapshot_supplies_boot_identity(self) -> None:
        boot = Boot("standalone", 12)
        with Storage(self.wlan) as wlan:
            wlan.save(
                replace(
                    sample_scan(Observation(_ADDRESS.lower(), 2412, signal_dbm=-65.0)),
                    boot=boot,
                )
            )
        self.assertEqual(
            read_signal_bins(self.wlan, self.bt, self.registry, limit=1),
            ([boot], (Counter({(12, -65): 1}), Counter(), Counter())),
        )

    def test_conflicting_boot_identity_is_rejected(self) -> None:
        register_boot(self.registry, "first")
        with Storage(self.wlan) as wlan:
            wlan.save(replace(sample_scan(), boot=Boot("different", 1)))
        with self.assertRaisesRegex(RuntimeError, "disagree on boot numbering"):
            read_signal_bins(self.wlan, self.bt, self.registry, limit=10)

    def test_render_failure_preserves_preexisting_image(self) -> None:
        self.output.write_bytes(b"previous")
        with Storage(self.wlan):
            pass

        def fail_render(panels: object, boots: list[Boot], output: Path) -> None:
            output.write_bytes(b"incomplete")
            raise RuntimeError("render failed")

        with (
            patch("heatmap._render", side_effect=fail_render),
            self.assertRaisesRegex(RuntimeError, "render failed"),
        ):
            write_heatmap(self.wlan, self.bt, self.registry, self.output, limit=10)
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertFalse(self.bt.exists())

    def test_cli_renders_once_and_opens_or_sends(self) -> None:
        config = AppConfig(database_path=self.wlan)
        for extra in ([], ["--send"]):
            with (
                self.subTest(extra=extra),
                patch.object(commands, "CONFIG", config),
                patch.object(commands, "BT_DATABASE_PATH", self.bt),
                patch.object(commands, "BOOT_DATABASE_PATH", self.registry),
                patch("commands.write_heatmap") as write,
                patch("commands.open_heatmap") as viewer,
                patch("commands.send_file", return_value=8) as send,
                redirect_stdout(io.StringIO()) as stdout,
            ):
                result = commands.main(
                    ["heatmap", "--boots", "30", "--output", str(self.output), *extra]
                )
                write.assert_called_once_with(
                    self.wlan, self.bt, self.registry, self.output, limit=30
                )
                if extra:
                    self.assertEqual(result, 8)
                    self.assertEqual(stdout.getvalue(), "")
                    send.assert_called_once_with(self.output)
                    viewer.assert_not_called()
                else:
                    self.assertEqual(result, 0)
                    self.assertEqual(stdout.getvalue(), f"{self.output}\n")
                    viewer.assert_called_once_with(self.output)
                    send.assert_not_called()

    def test_viewer_runs_only_with_a_display(self) -> None:
        with (
            patch("heatmap.shutil.which", return_value="/usr/bin/xdg-open"),
            patch("heatmap.subprocess.Popen") as spawn,
            patch.dict("os.environ", {}, clear=True),
        ):
            open_heatmap(self.output)
            spawn.assert_not_called()
            with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}):
                open_heatmap(self.output)
            spawn.assert_called_once_with(
                ["/usr/bin/xdg-open", str(self.output)], start_new_session=True
            )
