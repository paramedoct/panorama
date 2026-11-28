"""Observed SSID lists and retained scan summaries."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from storage.database import SCHEMA_VERSION, connect_readonly


@dataclass(frozen=True)
class SsidSummary:
    ssid_bytes: bytes | None
    boot_number: int
    elapsed_s: int
    detection_count: int


def list_ssids(path: Path) -> list[SsidSummary]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as reader:
        rows = reader.execute(
            """
            WITH detections AS (
                SELECT DISTINCT n.ssid_bytes, b.boot_number, s.started_elapsed_s, s.id
                FROM observation_record AS r
                JOIN scan AS s ON s.id = r.scan_id
                JOIN boot AS b ON b.boot_id = s.boot_id
                JOIN observation_profile AS p ON p.id = r.profile_id
                JOIN network_name AS n ON n.id = p.name_id
            ),
            ranked AS (
                SELECT *, count(*) OVER (PARTITION BY ssid_bytes) AS detections,
                    row_number() OVER (
                        PARTITION BY ssid_bytes
                        ORDER BY boot_number DESC, started_elapsed_s DESC, id DESC
                    ) AS rank
                FROM detections
            )
            SELECT ssid_bytes, boot_number, started_elapsed_s, detections
            FROM ranked WHERE rank = 1
            ORDER BY boot_number DESC, started_elapsed_s DESC, ssid_bytes
            """
        )
        return [
            SsidSummary(raw, boot, elapsed, count) for raw, boot, elapsed, count in rows
        ]


def _latest_scan(
    reader: Connection, *, error: bool = False
) -> dict[str, object] | None:
    condition = "WHERE s.error IS NOT NULL" if error else ""
    row = reader.execute(
        f"""
        SELECT s.id, s.boot_id, b.boot_number, s.finished_elapsed_s, s.status, s.error
        FROM scan AS s JOIN boot AS b ON b.boot_id = s.boot_id
        {condition}
        ORDER BY b.boot_number DESC, s.finished_elapsed_s DESC, s.id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    scan_id, boot_id, boot_number, elapsed_s, status, message = row
    return {
        "id": scan_id,
        "boot_id": boot_id,
        "boot_number": boot_number,
        "elapsed_s": elapsed_s,
        "status": status,
        "error": message,
    }


def summarize(path: Path, *, schema_version: int = SCHEMA_VERSION) -> dict[str, object]:
    if not path.exists():
        return {"available": False}
    with closing(connect_readonly(path)) as reader:
        reader.execute("BEGIN")
        version = reader.execute("PRAGMA user_version").fetchone()[0]
        if version != schema_version:
            raise RuntimeError(f"unsupported database schema version: {version}")
        counts = dict(
            reader.execute("SELECT status, count(*) FROM scan GROUP BY status")
        )
        return {
            "available": True,
            "successful_scans": counts.get("success", 0),
            "failed_scans": sum(
                counts.get(status, 0) for status in ("failed", "timeout", "cancelled")
            ),
            "counts_by_status": counts,
            "last_scan": _latest_scan(reader),
            "last_error": _latest_scan(reader, error=True),
        }
