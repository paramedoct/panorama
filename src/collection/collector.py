from __future__ import annotations

import logging
import os
import signal
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from types import FrameType
from typing import Protocol

from collection.scanner import Scanner
from config import AppConfig
from model import Boot, Observation, Scan, ScanError, ScanStatus
from storage.database import Storage
from storage.metrics import StorageMetrics
from system.json_file import write_json
from system.runtime_status import RuntimeStatus

_LOG = logging.getLogger(__name__)


class Clock(Protocol):
    def monotonic_ms(self) -> int: ...

    def wait(self, stop: Event, seconds: float) -> None: ...


class SystemClock:
    def monotonic_ms(self) -> int:
        return time.monotonic_ns() // 1_000_000

    def wait(self, stop: Event, seconds: float) -> None:
        stop.wait(seconds)


@contextmanager
def shutdown_signals(stop: Event) -> Iterator[None]:
    def handle(signum: int, frame: FrameType | None) -> None:
        stop.set()

    previous = {
        sig: signal.signal(sig, handle) for sig in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


class Collector:
    def __init__(
        self,
        config: AppConfig,
        scanner: Scanner,
        status_path: Path,
        *,
        clock: Clock | None = None,
        stop: Event | None = None,
        boot: Boot,
    ) -> None:
        self.config = config
        self.scanner = scanner
        self.status_path = status_path
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.stop = stop if stop is not None else Event()
        self.boot = boot
        self.successful_scans = 0
        self.failed_scans = 0
        self.skipped_periods = 0
        self.state: RuntimeStatus = {
            "pid": os.getpid(),
            "boot_id": boot.boot_id,
            "boot_number": boot.boot_number,
            "invocation_id": os.environ.get("INVOCATION_ID"),
            "last_result_success": None,
            "last_result_elapsed_s": None,
            "stale_after_s": max(180, config.interval_s * 2 + config.timeout_s),
            "database_path": str(config.database_path),
            "device": config.device,
            "started_elapsed_s": self.clock.monotonic_ms() // 1_000,
            "running": True,
            "successful_scans": 0,
            "failed_scans": 0,
            "skipped_periods": 0,
            "last_scan_elapsed_s": None,
            "last_commit_elapsed_s": None,
            "last_error": None,
            "last_error_elapsed_s": None,
            "last_scan_id": None,
        }

    def _publish(self) -> None:
        self.state["updated_elapsed_s"] = self.clock.monotonic_ms() // 1_000
        self.state["successful_scans"] = self.successful_scans
        self.state["failed_scans"] = self.failed_scans
        self.state["skipped_periods"] = self.skipped_periods
        write_json(self.status_path, self.state)

    def _scan(self) -> Scan:
        started_elapsed_s = self.clock.monotonic_ms() // 1_000
        status: ScanStatus = "success"
        error: str | None = None
        observations: tuple[Observation, ...] = ()
        try:
            observations = self.scanner.scan(self.config.timeout_s, self.stop)
        except ScanError as failure:
            status, error = failure.status, str(failure)
            if status != "cancelled":
                _LOG.warning("scan %s: %s", status, error)
        return Scan(
            self.config.device,
            started_elapsed_s,
            self.clock.monotonic_ms() // 1_000,
            self.boot,
            status,
            error,
            observations,
        )

    def _record_scan(self, scan: Scan) -> None:
        self.state["last_scan_elapsed_s"] = scan.finished_elapsed_s
        self.state["last_scan_status"] = scan.status
        self.state["last_observation_count"] = len(scan.observations)

    def _record_commit(self, scan: Scan, scan_id: int) -> None:
        self.state["last_scan_id"] = scan_id
        self.state["last_commit_elapsed_s"] = self.clock.monotonic_ms() // 1_000
        self.state["last_result_success"] = scan.status == "success"
        self.state["last_result_elapsed_s"] = self.state["last_commit_elapsed_s"]
        if scan.status == "success":
            self.successful_scans += 1
        else:
            self.failed_scans += 1
        if scan.error is not None:
            self.state["last_error"] = scan.error
            self.state["last_error_elapsed_s"] = scan.finished_elapsed_s

    def run(self) -> None:
        try:
            self._publish()
            self.scanner.prepare(self.stop)
            with Storage(self.config.database_path) as storage:
                metrics = StorageMetrics(
                    storage.connection,
                    self.config.database_path,
                    self.clock.monotonic_ms(),
                    max_gap_ms=max(
                        180, self.config.interval_s * 2 + self.config.timeout_s
                    )
                    * 1_000,
                )
                interval_ms = self.config.interval_s * 1_000
                deadline = self.clock.monotonic_ms()
                while not self.stop.is_set():
                    self.clock.wait(
                        self.stop,
                        max(0.0, (deadline - self.clock.monotonic_ms()) / 1_000),
                    )
                    if self.stop.is_set():
                        break
                    scan = self._scan()
                    self._record_scan(scan)
                    try:
                        scan_id = storage.save(scan)
                    except sqlite3.OperationalError as error:
                        # Extended result codes retain the primary code in the low byte.
                        if (
                            getattr(error, "sqlite_errorcode", 0) & 0xFF
                            != sqlite3.SQLITE_BUSY
                        ):
                            raise
                        self.state["last_error"] = str(error)
                        self.state["last_error_elapsed_s"] = (
                            self.clock.monotonic_ms() // 1_000
                        )
                        _LOG.warning(
                            "skipping scan after database contention: %s", error
                        )
                    else:
                        self._record_commit(scan, scan_id)
                        self.state["storage_metrics"] = metrics.record(
                            storage.connection,
                            monotonic_ms=self.clock.monotonic_ms(),
                            observation_count=len(scan.observations),
                            boot_number=self.boot.boot_number,
                            started_elapsed_s=scan.started_elapsed_s,
                            scan_id=scan_id,
                            successful_scans=self.successful_scans,
                            failed_scans=self.failed_scans,
                            success=scan.status == "success",
                        )
                    deadline += interval_ms
                    now = self.clock.monotonic_ms()
                    if deadline < now:
                        skipped = (now - deadline + interval_ms - 1) // interval_ms
                        deadline += skipped * interval_ms
                        self.skipped_periods += skipped
                    self._publish()
        except ScanError as error:
            if error.status != "cancelled":
                self.state["last_error"] = str(error)
                self.state["last_error_elapsed_s"] = self.clock.monotonic_ms() // 1_000
                _LOG.exception("collector startup failed")
                raise
        except Exception as error:
            self.state["last_error"] = str(error)
            self.state["last_error_elapsed_s"] = self.clock.monotonic_ms() // 1_000
            _LOG.exception("collector failed")
            raise
        finally:
            self.state["running"] = False
            try:
                self._publish()
            except OSError:
                _LOG.exception("cannot publish final status")
