from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from storage.database import Layout
from storage.heatmap import SIGNAL_BIN_DB, SignalBins, read_signal_bins

_PANELS = ("Wi-Fi", "BT / BLE", "BT / Classic")
_COLORS = ("#edf2f8", "#a3c8d8", "#5096b3", "#2a5b95", "#1d275d")
_INK = "#192744"


def _render(
    panels: tuple[SignalBins, SignalBins, SignalBins], minutes: int, output: Path
) -> None:
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.cm import ScalarMappable
        from matplotlib.collections import PatchCollection
        from matplotlib.colors import LinearSegmentedColormap, Normalize
        from matplotlib.figure import Figure
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import MaxNLocator, MultipleLocator
    except ImportError as error:
        raise RuntimeError(
            "heatmap requires Matplotlib; run ./3rdparty/setup-debian.sh"
        ) from error

    levels = {strength for bins in panels for _, strength in bins}
    lower = min(-100, min(levels, default=-100))
    upper = max(-30, max(levels, default=-35) + SIGNAL_BIN_DB)
    maximum = max((count for bins in panels for count in bins.values()), default=1)
    scale = Normalize(vmin=0, vmax=ceil(maximum / 4) * 4)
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
        axis.set_xlim(0, minutes)
        axis.set_ylim(lower, upper)
        axis.set_axisbelow(False)
        axis.grid(which="both", color="white", linewidth=0.45)
        axis.tick_params(which="minor", length=0)
        axis.spines[["top", "right"]].set_visible(False)
        if bins:
            patches = [
                Rectangle((minute, strength), 1, SIGNAL_BIN_DB)
                for minute, strength in bins
            ]
            collection = PatchCollection(patches, cmap=colors, norm=scale)
            collection.set_array(list(bins.values()))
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

    axes[0].xaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
    axes[0].yaxis.set_major_locator(MultipleLocator(10))
    axes[0].yaxis.set_minor_locator(MultipleLocator(SIGNAL_BIN_DB))
    if minutes <= 120:
        axes[0].xaxis.set_minor_locator(MultipleLocator(1))
    figure.supxlabel("Elapsed time (min)", x=0.48, y=0.03, fontsize=12, color=_INK)
    figure.supylabel(
        "Signal strength (dBm)", x=0.012, y=0.5145, fontsize=11, color=_INK
    )
    legend = figure.add_axes((0.916, 0.145, 0.0125, 0.739))
    legend.set_title("Count", fontsize=11, color=_INK, loc="left")
    figure.colorbar(
        ScalarMappable(norm=scale, cmap=colors),
        cax=legend,
        ticks=MaxNLocator(nbins=4, integer=True),
    )
    canvas.print_png(str(output))


def write_heatmap(
    wlan_path: Path,
    bt_path: Path,
    output: Path,
    *,
    minutes: int,
    layout: Layout,
) -> None:
    if output.suffix.lower() != ".png":
        raise ValueError("heatmap output must have a .png extension")
    if output.resolve() in (wlan_path.resolve(), bt_path.resolve()):
        raise ValueError("heatmap output must differ from the source databases")
    if minutes < 1:
        raise ValueError("heatmap minutes must be positive")
    end = datetime.now(UTC)
    try:
        start = end - timedelta(minutes=minutes)
    except OverflowError as error:
        raise ValueError("heatmap time window is too large") from error
    panels = read_signal_bins(wlan_path, bt_path, start, end, layout=layout)

    with TemporaryDirectory(
        prefix=".panorama-heatmap-", dir=output.parent
    ) as directory:
        temporary = Path(directory) / "heatmap.png"
        _render(panels, minutes, temporary)
        temporary.replace(output)


def open_heatmap(output: Path) -> None:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    viewer = shutil.which("xdg-open")
    if viewer is not None:
        subprocess.Popen([viewer, str(output)], start_new_session=True)
