from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from threading import Event

from model import Boot, ScanError, ScanStatus
from radio.bt.database import open_bt_database, save_bt_scan
from radio.bt.model import BluetoothReports, BtScan
from radio.bt.scanner import BtScanner, open_bt_scanner
from system.json_file import write_json
from system.lifecycle import Clock, SystemClock
from system.runtime_status import RuntimeStatus

_LOG = logging.getLogger(__name__)
_INTERVAL_MS = 60_000
_STALE_AFTER_S = 3 * (_INTERVAL_MS // 1_000)


class BtCollector:
    def __init__(
        self,
        database_path: Path,
        stop: Event,
        *,
        status_path: Path,
        boot: Boot,
        clock: Clock | None = None,
    ) -> None:
        self.database_path = database_path
        self.stop = stop
        self.status_path = status_path
        self.boot = boot
        self.clock = clock if clock is not None else SystemClock()
        self.state: RuntimeStatus = {
            "device": "hci0",
            "boot_id": boot.boot_id,
            "boot_number": boot.boot_number,
            "invocation_id": os.environ.get("INVOCATION_ID"),
            "last_result_success": None,
            "last_result_elapsed_s": None,
            "stale_after_s": _STALE_AFTER_S,
            "database_path": str(database_path),
            "running": False,
            "started_elapsed_s": self.clock.monotonic_ms() // 1_000,
            "last_error": None,
            "last_error_elapsed_s": None,
            "last_scan_id": None,
            "last_scan_elapsed_s": None,
            "last_scan_status": None,
            "last_observation_count": None,
        }

    def _publish(self) -> None:
        self.state["updated_elapsed_s"] = self.clock.monotonic_ms() // 1_000
        write_json(self.status_path, self.state)

    def _record_error(self, error: str) -> None:
        self.state["last_error"] = error
        self.state["last_error_elapsed_s"] = self.clock.monotonic_ms() // 1_000

    def _scan(self, scanner: BtScanner, deadline_ms: int) -> BtScan:
        started_elapsed_s = self.clock.monotonic_ms() // 1_000
        status: ScanStatus = "success"
        error = None
        reports = BluetoothReports()
        try:
            remaining_s = max(0.0, (deadline_ms - self.clock.monotonic_ms()) / 1_000)
            reports = scanner.collect(remaining_s, self.stop)
        except ScanError as failure:
            status, error = failure.status, str(failure)
        except OSError as failure:
            status, error = "failed", str(failure)
        if error is not None and status != "cancelled":
            _LOG.warning("Bluetooth scan %s: %s", status, error)
        return BtScan(
            started_elapsed_s,
            self.clock.monotonic_ms() // 1_000,
            self.boot,
            status,
            error,
            reports.ble,
            reports.classic,
            reports.classic_names,
        )

    def run(self, *, ready: Callable[[], None] | None = None) -> None:
        try:
            self._publish()
            if self.stop.is_set():
                return
            with ExitStack() as channel:
                scanner: BtScanner | None = channel.enter_context(
                    open_bt_scanner(self.stop)
                )
                with open_bt_database(self.database_path) as connection:
                    if self.stop.is_set():
                        return
                    self.state["running"] = True
                    self._publish()
                    if ready is not None:
                        ready()
                    deadline = self.clock.monotonic_ms() + _INTERVAL_MS
                    while not self.stop.is_set():
                        if scanner is None:
                            # Retry the adapter at the start of the next window.
                            next_start = deadline - _INTERVAL_MS
                            self.clock.wait(
                                self.stop,
                                max(
                                    0.0,
                                    (next_start - self.clock.monotonic_ms()) / 1_000,
                                ),
                            )
                            if self.stop.is_set():
                                break
                            scanner = channel.enter_context(open_bt_scanner(self.stop))
                        scan = self._scan(scanner, deadline)
                        if scan.status != "success":
                            channel.close()
                            scanner = None
                        scan_id = save_bt_scan(connection, scan)
                        self.state["last_result_success"] = scan.status == "success"
                        self.state["last_result_elapsed_s"] = (
                            self.clock.monotonic_ms() // 1_000
                        )
                        self.state["last_scan_id"] = scan_id
                        self.state["last_scan_elapsed_s"] = scan.finished_elapsed_s
                        self.state["last_scan_status"] = scan.status
                        self.state["last_observation_count"] = len(scan.reports) + len(
                            scan.classic_reports
                        )
                        if scan.error is not None:
                            self._record_error(scan.error)
                        self._publish()
                        deadline += _INTERVAL_MS
                        now = self.clock.monotonic_ms()
                        # The deadline marks the end of a collection window.
                        if deadline <= now:
                            skipped = (now - deadline) // _INTERVAL_MS + 1
                            deadline += skipped * _INTERVAL_MS
        except ScanError as error:
            if error.status != "cancelled":
                self._record_error(str(error))
                raise
        except (OSError, RuntimeError, sqlite3.Error) as error:
            self._record_error(str(error))
            raise
        finally:
            self.state["running"] = False
            try:
                self._publish()
            except OSError:
                _LOG.exception("cannot publish final Bluetooth status")
