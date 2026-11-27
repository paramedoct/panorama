from __future__ import annotations

import io
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import commands
from config import AppConfig
from heatmap import open_heatmap, write_heatmap
from model import BleReport, BtScan, ClassicReport, Observation, Scan
from storage.bt_database import open_bt_database, save_bt_scan
from storage.database import Layout, open_storage
from storage.heatmap import read_signal_bins

_ADDRESS = "AA:BB:CC:DD:EE:FF"
_LAYOUTS: tuple[Layout, ...] = ("single", "monthly")


class HeatmapTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wlan = root / "wlan.sqlite3"
        self.bt = root / "bt.sqlite3"
        self.output = root / "heatmap.png"

    def test_shared_time_and_signal_bins_with_both_wlan_layouts(self) -> None:
        start = datetime(2026, 1, 31, 23, 59, 30, 500_000, tzinfo=UTC)
        boundary = start + timedelta(minutes=1)
        end = start + timedelta(minutes=2)
        korean_timezone = timezone(timedelta(hours=9))
        for layout in _LAYOUTS:
            wlan_path = self.wlan.with_name(layout)
            with self.subTest(layout=layout), open_storage(wlan_path, layout) as wlan:
                for instant in (
                    start - timedelta(microseconds=1),
                    start,
                    boundary,
                    end,
                ):
                    timestamp = instant.astimezone(korean_timezone).isoformat()
                    wlan.save(
                        Scan(
                            "wlan0",
                            timestamp,
                            timestamp,
                            0,
                            0,
                            "boot",
                            "success",
                            observations=(
                                Observation(_ADDRESS.lower(), 2412, signal_dbm=-65.1),
                                Observation(_ADDRESS.lower(), 5180),
                            ),
                        ),
                    )

        with open_bt_database(self.bt) as connection:
            save_bt_scan(
                connection,
                BtScan(
                    start.isoformat(),
                    end.isoformat(),
                    "success",
                    None,
                    (
                        BleReport(0, _ADDRESS, boundary, 0, -65, b""),
                        BleReport(1, _ADDRESS, boundary, 0, None, b""),
                    ),
                    (ClassicReport(_ADDRESS, start, -74, b""),),
                ),
            )
        for layout in _LAYOUTS:
            with self.subTest(layout=layout):
                self.assertEqual(
                    read_signal_bins(
                        self.wlan.with_name(layout), self.bt, start, end, layout=layout
                    ),
                    (
                        Counter({(0, -70): 1, (1, -70): 1}),
                        Counter({(1, -65): 1}),
                        Counter({(0, -75): 1}),
                    ),
                )

    def test_render_failure_preserves_preexisting_image(self) -> None:
        self.output.write_bytes(b"previous")
        with open_storage(self.wlan):
            pass

        def fail_render(panels: object, minutes: int, output: Path) -> None:
            output.write_bytes(b"incomplete")
            raise RuntimeError("render failed")

        with (
            patch("heatmap._render", side_effect=fail_render),
            self.assertRaisesRegex(RuntimeError, "render failed"),
        ):
            write_heatmap(self.wlan, self.bt, self.output, minutes=60, layout="single")
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertFalse(self.bt.exists())

    def test_cli_renders_once_and_opens_or_sends(self) -> None:
        config = AppConfig(database_path=self.wlan, database_layout="monthly")
        for extra in ([], ["--send"]):
            with (
                self.subTest(extra=extra),
                patch.object(commands, "CONFIG", config),
                patch.object(commands, "BT_DATABASE_PATH", self.bt),
                patch("commands.write_heatmap") as write,
                patch("commands.open_heatmap") as viewer,
                patch("commands.send_file", return_value=8) as send,
                redirect_stdout(io.StringIO()) as stdout,
            ):
                result = commands.main(
                    ["heatmap", "--minutes", "30", "--output", str(self.output), *extra]
                )
                write.assert_called_once_with(
                    self.wlan, self.bt, self.output, minutes=30, layout="monthly"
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
