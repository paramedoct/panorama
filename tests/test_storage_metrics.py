from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from model import Observation
from storage.database import Storage
from storage.metrics import StorageMetrics, logical_size
from tests.helpers import sample_scan
from tests.test_collector import simulated_collector


class StorageMetricsTests(unittest.TestCase):
    def test_collector_publishes_committed_observation_counts(self) -> None:
        with simulated_collector([1, 1, 1], ["success", "timeout", "success"]) as (
            collector,
            _,
            root,
        ):
            with self.assertLogs("collection.collector", level="WARNING"):
                collector.run()
            runtime = json.loads((root / "status.json").read_text())
            self.assertEqual(runtime["storage_metrics"]["retained_observations"], 2)

    def test_counts_existing_and_new_records_without_repeated_full_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path) as store:
                scan = sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412))
                store.save(scan)
                metrics = StorageMetrics(store.connection, path, 0)
                self.assertEqual(metrics.observations, 1)
                statements: list[str] = []
                store.connection.set_trace_callback(statements.append)
                scan_id = store.save(scan)
                result = metrics.record(
                    store.connection,
                    monotonic_ms=60_000,
                    observation_count=1,
                    boot_number=scan.boot.boot_number,
                    started_elapsed_s=scan.started_elapsed_s,
                    scan_id=scan_id,
                    successful_scans=1,
                    failed_scans=0,
                    success=True,
                )
                self.assertEqual(result["retained_observations"], 2)
                point = {"boot_number": 1, "elapsed_s": scan.started_elapsed_s}
                self.assertEqual(result["first_observation"], point)
                self.assertEqual(result["last_observation"], point)
                self.assertFalse(any("count(" in sql.lower() for sql in statements))
                self.assertIsNone(result["growth_bytes_per_second"])

    def test_logical_size_ignores_checkpoint_and_wal_file_length(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path) as store:
                store.save(sample_scan(Observation("aa:bb:cc:dd:ee:ff", 2412)))
                before = logical_size(store.connection)
                wal = Path(str(path) + "-wal")
                self.assertGreater(wal.stat().st_size, 0)
                store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.assertEqual(wal.stat().st_size, 0)
                self.assertEqual(logical_size(store.connection), before)

    def test_growth_window_and_invalid_estimate_conditions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.db"
            with Storage(path) as store:
                metrics = StorageMetrics(store.connection, path, 0)
                initial_bytes = logical_size(store.connection)
                result: dict[str, object] = {}
                for index in range(1, 11):
                    with patch(
                        "storage.metrics.logical_size",
                        return_value=initial_bytes + index * 4096,
                    ):
                        result = metrics.record(
                            store.connection,
                            monotonic_ms=index * 60_000,
                            observation_count=1,
                            boot_number=1,
                            started_elapsed_s=index * 60,
                            scan_id=index,
                            successful_scans=index,
                            failed_scans=0,
                            success=True,
                        )
                self.assertAlmostEqual(
                    float(str(result["growth_bytes_per_second"])), 40_960 / 600
                )
                self.assertEqual(result["measurement_seconds"], 600)
                with patch("storage.metrics.logical_size", return_value=initial_bytes):
                    result = metrics.record(
                        store.connection,
                        monotonic_ms=660_000,
                        observation_count=0,
                        boot_number=1,
                        started_elapsed_s=660,
                        scan_id=11,
                        successful_scans=10,
                        failed_scans=1,
                        success=False,
                    )
                self.assertIsNone(result["growth_bytes_per_second"])
                self.assertEqual(
                    result["growth_unknown_reason"], "latest scan was not successful"
                )
                self.assertEqual(result["measurement_seconds"], 0)
                with patch("storage.metrics.logical_size", return_value=initial_bytes):
                    result = metrics.record(
                        store.connection,
                        monotonic_ms=1_000_000,
                        observation_count=1,
                        boot_number=1,
                        started_elapsed_s=1000,
                        scan_id=12,
                        successful_scans=11,
                        failed_scans=1,
                        success=True,
                    )
                self.assertEqual(result["measurement_seconds"], 0)
                self.assertIsNone(result["growth_bytes_per_second"])


if __name__ == "__main__":
    unittest.main()
