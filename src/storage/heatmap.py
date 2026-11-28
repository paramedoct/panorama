"""Read per-boot signal-strength histograms from the observation databases."""

from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, closing
from math import floor, isfinite
from pathlib import Path
from sqlite3 import Connection

from model import Boot
from storage.database import connect_readonly

SIGNAL_BIN_DB = 5
type SignalBins = Counter[tuple[int, int]]


def _open_snapshot(stack: ExitStack, path: Path) -> Connection | None:
    if not path.exists():
        return None
    reader = stack.enter_context(closing(connect_readonly(path)))
    reader.execute("BEGIN")
    return reader


def _latest_boots(readers: tuple[Connection | None, ...], limit: int) -> list[Boot]:
    by_id: dict[str, int] = {}
    by_number: dict[int, str] = {}
    for reader in readers:
        if reader is None:
            continue
        for boot_id, number in reader.execute(
            "SELECT boot_id, boot_number FROM boot ORDER BY boot_number DESC LIMIT ?",
            (limit,),
        ):
            if (
                by_id.setdefault(boot_id, number) != number
                or by_number.setdefault(number, boot_id) != boot_id
            ):
                raise RuntimeError("measurement databases disagree on boot numbering")
    return [Boot(by_number[number], number) for number in sorted(by_number)[-limit:]]


def _read_bins(
    reader: Connection | None, cutoff: int, table: str, column: str
) -> SignalBins:
    bins: SignalBins = Counter()
    if reader is None:
        return bins
    for number, signal in reader.execute(
        f"""
        SELECT b.boot_number, o.{column}
        FROM boot AS b
        JOIN scan AS s ON s.boot_id = b.boot_id
        JOIN {table} AS o ON o.scan_id = s.id
        WHERE b.boot_number >= ? AND o.{column} IS NOT NULL
        """,
        (cutoff,),
    ):
        if isfinite(signal):
            dbm = floor(signal / SIGNAL_BIN_DB) * SIGNAL_BIN_DB
            bins[number, dbm] += 1
    return bins


def read_signal_bins(
    wlan_path: Path, bt_path: Path, boot_path: Path, *, limit: int
) -> tuple[list[Boot], tuple[SignalBins, SignalBins, SignalBins]]:
    if not 1 <= limit <= 2**63 - 1:
        raise ValueError("heatmap boot count must be a positive SQLite integer")
    with ExitStack() as stack:
        wlan = _open_snapshot(stack, wlan_path)
        bt = _open_snapshot(stack, bt_path)
        with ExitStack() as registry_stack:
            registry = _open_snapshot(registry_stack, boot_path)
            if wlan is None and bt is None and registry is None:
                raise FileNotFoundError("no measurement database found")
            boots = _latest_boots((wlan, bt, registry), limit)
        if not boots:
            return boots, (Counter(), Counter(), Counter())
        cutoff = boots[0].boot_number
        return boots, (
            _read_bins(wlan, cutoff, "observation_record", "signal_dbm"),
            _read_bins(bt, cutoff, "observation", "rssi_dbm"),
            _read_bins(bt, cutoff, "classic_observation", "rssi_dbm"),
        )
