from __future__ import annotations

import io
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import commands
from heatmap import _render, open_heatmap, write_heatmap
from model import Boot
from radio.bt.database import open_bt_database, save_bt_scan
from radio.bt.model import BleReport, BtScan, ClassicReport
from radio.wlan.config import WlanConfig
from radio.wlan.database import Storage
from radio.wlan.model import Observation
from storage.boots import register_boot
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
                            Observation(
                                _ADDRESS.lower(), 2412, b"wifi", signal_dbm=-65.1
                            ),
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
                Counter({(2, -65): 1, (4, -65): 1}),
                Counter({(2, -65): 1}),
                Counter({(2, -75): 1}),
            ),
        )

    def test_single_radio_snapshot_supplies_boot_identity(self) -> None:
        boot = Boot("standalone", 12)
        with Storage(self.wlan) as wlan:
            wlan.save(
                replace(
                    sample_scan(
                        Observation(_ADDRESS.lower(), 2412, b"wifi", signal_dbm=-65.0)
                    ),
                    boot=boot,
                )
            )
        self.assertEqual(
            read_signal_bins(self.wlan, self.bt, self.registry, limit=1),
            ([boot], (Counter({(12, -65): 1}), Counter(), Counter())),
        )

    def test_each_bin_counts_distinct_ssids_and_bluetooth_devices(self) -> None:
        boot = register_boot(self.registry, "first")
        other_address = "00:11:22:33:44:55"
        wifi = Observation(_ADDRESS.lower(), 2412, b"wifi", signal_dbm=-70.6)
        scan = replace(
            sample_scan(
                wifi,
                replace(wifi, bssid=other_address, signal_dbm=-73),
                replace(wifi, frequency_mhz=5180, signal_dbm=-70),
                replace(wifi, bssid="aa:bb:cc:dd:ee:00", ssid_bytes=b"other"),
                replace(wifi, bssid="aa:bb:cc:dd:ee:11", ssid_bytes=b""),
                replace(wifi, bssid="aa:bb:cc:dd:ee:22", ssid_bytes=None),
            ),
            boot=boot,
        )
        with Storage(self.wlan) as wlan:
            wlan.save(scan)
            wlan.save(scan)
        ble = BleReport(0, _ADDRESS, 1, 0, -65, b"")
        static = replace(ble, address_type=1, address="CA:BB:CC:DD:EE:FF")
        rpa = BleReport(1, "4A:BB:CC:DD:EE:FF", 1, 0, -55, b"")
        nrpa = BleReport(1, "0A:BB:CC:DD:EE:FF", 1, 0, -60, b"")
        classic = ClassicReport(_ADDRESS, 1, -73, b"")
        with open_bt_database(self.bt) as bt:
            for _ in range(2):
                save_bt_scan(
                    bt,
                    BtScan(
                        0,
                        1,
                        boot,
                        "success",
                        None,
                        (
                            ble,
                            replace(ble, address_type=1),
                            static,
                            rpa,
                            nrpa,
                            replace(rpa, address_type=0),
                        ),
                        (
                            classic,
                            replace(classic, address=other_address, rssi_dbm=-78),
                        ),
                    ),
                )
        self.assertEqual(
            read_signal_bins(self.wlan, self.bt, self.registry, limit=10),
            (
                [boot],
                (
                    Counter({(1, -75): 2, (1, -70): 1}),
                    Counter({(1, -65): 3, (1, -55): 1}),
                    Counter({(1, -75): 1, (1, -80): 1}),
                ),
            ),
        )

    @unittest.skipUnless(find_spec("matplotlib"), "Matplotlib is unavailable")
    def test_boot_gridlines_separate_columns_and_labels_stay_centered(self) -> None:
        from matplotlib.backends.backend_agg import FigureCanvasAgg

        boots = [Boot(str(number), number) for number in range(11, 21)]
        with patch.object(FigureCanvasAgg, "print_png", autospec=True) as print_png:
            _render((Counter({(11, -65): 1}), Counter(), Counter()), boots, self.output)
        canvas = print_png.call_args.args[0]
        canvas.draw()

        for axis in canvas.figure.axes[:3]:
            labels = axis.get_xticklabels()
            self.assertEqual(
                [label.get_text() for label in labels],
                [str(boot.boot_number) for boot in boots],
            )
            self.assertEqual(
                [label.get_position()[0] for label in labels],
                [index + 0.5 for index in range(len(boots))],
            )
            self.assertFalse(any(line.get_visible() for line in axis.get_xgridlines()))
            self.assertEqual(
                [
                    tick.get_loc()
                    for tick in axis.xaxis.get_minor_ticks()
                    if tick.gridline.get_visible() and 0 < tick.get_loc() < len(boots)
                ],
                list(range(1, len(boots))),
            )

    @unittest.skipUnless(find_spec("matplotlib"), "Matplotlib is unavailable")
    def test_same_count_has_the_same_color_across_boots_and_panels(self) -> None:
        from matplotlib.backends.backend_agg import FigureCanvasAgg

        boots = [Boot("first", 1), Boot("second", 2)]
        panels = (
            Counter({(1, -65): 2, (2, -65): 2, (2, -80): 4}),
            Counter({(1, -75): 2}),
            Counter({(2, -65): 6}),
        )
        print_png = FigureCanvasAgg.print_png

        def verify_and_render(canvas: FigureCanvasAgg, filename: str) -> None:
            wifi, ble, classic, legend = canvas.figure.axes
            self.assertEqual(legend.get_title(loc="left"), "Count")
            self.assertEqual(legend.get_ylim(), (0, 6))
            wifi_colors, ble_colors, classic_colors = (
                axis.collections[0] for axis in (wifi, ble, classic)
            )
            self.assertEqual(wifi_colors.get_array().tolist(), [2, 2, 4])
            self.assertIs(wifi_colors.norm, ble_colors.norm)
            self.assertIs(wifi_colors.norm, classic_colors.norm)
            print_png(canvas, filename)
            colors = wifi_colors.get_facecolors().tolist()
            self.assertEqual(colors[0], colors[1])
            self.assertEqual(colors[0], ble_colors.get_facecolors().tolist()[0])
            self.assertNotEqual(colors[0], colors[2])

        with patch.object(FigureCanvasAgg, "print_png", verify_and_render):
            _render(panels, boots, self.output)
        self.assertTrue(self.output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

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
        config = WlanConfig(database_path=self.wlan)
        for extra in ([], ["--send"]):
            with (
                self.subTest(extra=extra),
                patch.object(commands, "WLAN_CONFIG", config),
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
