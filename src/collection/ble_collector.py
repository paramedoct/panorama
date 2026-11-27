from __future__ import annotations

import logging
from contextlib import ExitStack
from pathlib import Path
from threading import Event

from collection.ble_scanner import BleScanner, open_ble_scanner
from collection.collector import Clock, SystemClock
from model import BleReport, BleScan, ScanError, ScanStatus
from storage.ble_database import open_ble_database, save_ble_scan

_LOG = logging.getLogger(__name__)
_INTERVAL_MS = 60_000
_DURATION_S = 15


class BleCollector:
    def __init__(
        self, database_path: Path, stop: Event, *, clock: Clock | None = None
    ) -> None:
        self.database_path = database_path
        self.stop = stop
        self.clock = clock if clock is not None else SystemClock()

    def _scan(self, scanner: BleScanner) -> BleScan:
        started_at = self.clock.timestamp()
        status: ScanStatus = "success"
        error = None
        reports: tuple[BleReport, ...] = ()
        try:
            reports = scanner.scan(_DURATION_S, self.stop)
        except ScanError as failure:
            status, error = failure.status, str(failure)
        except OSError as failure:
            status, error = "failed", str(failure)
        if error is not None and status != "cancelled":
            _LOG.warning("BLE scan %s: %s", status, error)
        return BleScan(started_at, self.clock.timestamp(), status, error, reports)

    def run(self) -> None:
        if self.stop.is_set():
            return
        try:
            with ExitStack() as channel:
                scanner: BleScanner | None = channel.enter_context(
                    open_ble_scanner(self.stop)
                )
                with open_ble_database(self.database_path) as connection:
                    deadline = self.clock.monotonic_ms()
                    while not self.stop.is_set():
                        self.clock.wait(
                            self.stop,
                            max(0.0, (deadline - self.clock.monotonic_ms()) / 1_000),
                        )
                        if self.stop.is_set():
                            break
                        if scanner is None:
                            scanner = channel.enter_context(open_ble_scanner(self.stop))
                        scan = self._scan(scanner)
                        if scan.status != "success":
                            channel.close()
                            scanner = None
                        save_ble_scan(connection, scan)
                        deadline += _INTERVAL_MS
                        now = self.clock.monotonic_ms()
                        if deadline < now:
                            skipped = (
                                now - deadline + _INTERVAL_MS - 1
                            ) // _INTERVAL_MS
                            deadline += skipped * _INTERVAL_MS
        except ScanError as error:
            if error.status != "cancelled":
                raise
