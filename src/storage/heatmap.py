"""Read signal-strength histograms from the observation databases."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from math import ceil, floor, isfinite
from pathlib import Path

from storage.bt_history import has_classic_history
from storage.database import Layout, connect_readonly, month_of
from storage.history import sources

SIGNAL_BIN_DB = 5
_MINUTE = timedelta(minutes=1)

type SignalBins = Counter[tuple[int, int]]


def _count_bins(
    rows: Iterable[tuple[str, float]],
    start: datetime,
    end: datetime,
    bins: SignalBins,
) -> None:
    for timestamp, signal in rows:
        received = datetime.fromisoformat(timestamp)
        if start <= received < end and isfinite(signal):
            minute = (received - start) // _MINUTE
            dbm = floor(signal / SIGNAL_BIN_DB) * SIGNAL_BIN_DB
            bins[minute, dbm] += 1


def read_signal_bins(
    wlan_path: Path,
    bt_path: Path,
    start: datetime,
    end: datetime,
    *,
    layout: Layout,
) -> tuple[SignalBins, SignalBins, SignalBins]:
    wlan: SignalBins = Counter()
    ble: SignalBins = Counter()
    classic: SignalBins = Counter()
    has_wlan = wlan_path.exists()
    has_bt = bt_path.exists()
    if not has_wlan and not has_bt:
        raise FileNotFoundError("no Wi-Fi or Bluetooth database found")

    if has_wlan:
        first_month, last_month = month_of(start.isoformat()), month_of(end.isoformat())
        with sources(wlan_path, layout) as (paths, cutoff, _):
            for path in paths:
                if layout == "monthly" and not first_month <= path.stem <= last_month:
                    continue
                with closing(connect_readonly(path)) as reader:
                    rows = reader.execute(
                        """
                        SELECT s.started_at, o.signal_dbm
                        FROM scan AS s CROSS JOIN observation_record AS o
                          ON o.scan_id = s.id
                        WHERE s.id <= ? AND unixepoch(s.started_at) BETWEEN ? AND ?
                          AND o.signal_dbm IS NOT NULL
                        """,
                        (cutoff, floor(start.timestamp()), ceil(end.timestamp())),
                    )
                    _count_bins(rows, start, end, wlan)

    if has_bt:
        bounds = (
            start.astimezone(UTC).isoformat(timespec="microseconds"),
            end.astimezone(UTC).isoformat(timespec="microseconds"),
        )
        with closing(connect_readonly(bt_path)) as reader:
            reader.execute("BEGIN")
            rows = reader.execute(
                """
                SELECT received_at, rssi_dbm FROM observation
                WHERE received_at >= ? AND received_at < ? AND rssi_dbm IS NOT NULL
                """,
                bounds,
            )
            _count_bins(rows, start, end, ble)
            if has_classic_history(reader):
                rows = reader.execute(
                    """
                    SELECT received_at, rssi_dbm FROM classic_observation
                    WHERE received_at >= ? AND received_at < ? AND rssi_dbm IS NOT NULL
                    """,
                    bounds,
                )
                _count_bins(rows, start, end, classic)
    return wlan, ble, classic
