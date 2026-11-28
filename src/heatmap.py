from __future__ import annotations

import os
import shutil
import subprocess
from collections import Counter
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from model import Boot
from storage.heatmap import SIGNAL_BIN_DB, SignalBins, read_signal_bins

_PANELS = ("Wi-Fi", "BT / BLE", "BT / Classic")
_COLORS = ("#edf2f8", "#a3c8d8", "#5096b3", "#2a5b95", "#1d275d")
_INK = "#192744"


def _render(
    panels: tuple[SignalBins, SignalBins, SignalBins], boots: list[Boot], output: Path
) -> None:
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.cm import ScalarMappable
        from matplotlib.collections import PatchCollection
        from matplotlib.colors import LinearSegmentedColormap, Normalize
        from matplotlib.figure import Figure
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import MultipleLocator, PercentFormatter
    except ImportError as error:
        raise RuntimeError(
            "heatmap requires Matplotlib; run ./3rdparty/setup-debian.sh"
        ) from error

    levels = {strength for bins in panels for _, strength in bins}
    lower = min(-100, min(levels, default=-100))
    upper = max(-30, max(levels, default=-35) + SIGNAL_BIN_DB)
    scale = Normalize(vmin=0, vmax=1)
    positions = {boot.boot_number: index for index, boot in enumerate(boots)}
    colors = LinearSegmentedColormap.from_list("signal_density", _COLORS)
    figure = Figure(figsize=(14.4, 4.74), dpi=100, facecolor="white")
    canvas = FigureCanvasAgg(figure)
    axes = figure.subplots(1, 3, sharex=True, sharey=True)
    figure.subplots_adjust(
        left=0.061, right=0.897, bottom=0.145, top=0.884, wspace=0.09
    )

    for axis, title, bins in zip(axes, _PANELS, panels, strict=True):
        axis.set_title(title, loc="left", color=_INK, fontsize=14, fontweight="bold")
        axis.set_facecolor(_COLORS[0])
        axis.set_xlim(0, max(len(boots), 1))
        axis.set_ylim(lower, upper)
        axis.set_axisbelow(False)
        axis.grid(which="both", color="white", linewidth=0.45)
        axis.tick_params(which="minor", length=0)
        axis.spines[["top", "right"]].set_visible(False)
        if bins:
            totals: Counter[int] = Counter()
            for (number, _), count in bins.items():
                totals[number] += count
            patches = [
                Rectangle((positions[number], strength), 1, SIGNAL_BIN_DB)
                for number, strength in bins
            ]
            collection = PatchCollection(patches, cmap=colors, norm=scale)
            collection.set_array(
                [count / totals[number] for (number, _), count in bins.items()]
            )
            axis.add_collection(collection)
        else:
            axis.text(
                0.5,
                0.5,
                "No observations",
                transform=axis.transAxes,
                ha="center",
                va="center",
                color=_INK,
            )

    ticks = range(0, len(boots), max(1, ceil(len(boots) / 6)))
    axes[0].set_xticks(
        [index + 0.5 for index in ticks],
        [str(boots[index].boot_number) for index in ticks],
    )
    axes[0].xaxis.set_minor_locator(MultipleLocator(1))
    axes[0].yaxis.set_major_locator(MultipleLocator(10))
    axes[0].yaxis.set_minor_locator(MultipleLocator(SIGNAL_BIN_DB))
    figure.supxlabel("Boot number", x=0.48, y=0.03, fontsize=12, color=_INK)
    figure.supylabel(
        "Signal strength (dBm)", x=0.012, y=0.5145, fontsize=11, color=_INK
    )
    legend = figure.add_axes((0.916, 0.145, 0.0125, 0.739))
    legend.set_title("Share", fontsize=11, color=_INK, loc="left")
    figure.colorbar(
        ScalarMappable(norm=scale, cmap=colors),
        cax=legend,
        ticks=[0, 0.25, 0.5, 0.75, 1],
        format=PercentFormatter(xmax=1),
    )
    canvas.print_png(str(output))


def write_heatmap(
    wlan_path: Path,
    bt_path: Path,
    boot_path: Path,
    output: Path,
    *,
    limit: int,
) -> None:
    if output.suffix.lower() != ".png":
        raise ValueError("heatmap output must have a .png extension")
    if output.resolve() in {path.resolve() for path in (wlan_path, bt_path, boot_path)}:
        raise ValueError("heatmap output must differ from the source databases")
    boots, panels = read_signal_bins(wlan_path, bt_path, boot_path, limit=limit)

    with TemporaryDirectory(
        prefix=".panorama-heatmap-", dir=output.parent
    ) as directory:
        temporary = Path(directory) / "heatmap.png"
        _render(panels, boots, temporary)
        temporary.replace(output)


def open_heatmap(output: Path) -> None:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    viewer = shutil.which("xdg-open")
    if viewer is not None:
        subprocess.Popen([viewer, str(output)], start_new_session=True)
