"""Current boot observations and retained scan summaries."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import Literal

from storage.database import SCHEMA_VERSION, connect_readonly


@dataclass(frozen=True)
class ObservationCount:
    count: int
    radio: Literal["ble", "classic", "wlan"]
    name: str | bytes


def list_observation_counts(
    wlan_path: Path, bt_path: Path, boot_id: str
) -> list[ObservationCount]:
    counts: list[ObservationCount] = []
    if wlan_path.exists():
        with closing(connect_readonly(wlan_path)) as reader:
            rows = reader.execute(
                """
                SELECT coalesce(nullif(n.ssid_bytes, X''), a.bssid) AS name,
                    count(DISTINCT s.id)
                FROM scan AS s
                JOIN observation_record AS r ON r.scan_id = s.id
                JOIN access_point AS a ON a.id = r.ap_id
                JOIN observation_profile AS p ON p.id = r.profile_id
                JOIN network_name AS n ON n.id = p.name_id
                WHERE s.boot_id = ?
                GROUP BY name
                """,
                (boot_id,),
            )
            counts.extend(ObservationCount(count, "wlan", name) for name, count in rows)
    if bt_path.exists():
        with closing(connect_readonly(bt_path)) as reader:
            rows = reader.execute(
                """
                WITH scans AS (SELECT id FROM scan WHERE boot_id = ?)
                SELECT 'ble', coalesce(nullif(n.name, ''), o.address), count(*)
                FROM scans AS s JOIN observation AS o ON o.scan_id = s.id
                LEFT JOIN advertised_name AS n USING (address, address_type)
                GROUP BY o.address, o.address_type, n.name
                UNION ALL
                SELECT 'classic', coalesce(nullif(n.name, ''), o.address), count(*)
                FROM scans AS s JOIN classic_observation AS o ON o.scan_id = s.id
                LEFT JOIN classic_name AS n USING (address)
                GROUP BY o.address, n.name
                """,
                (boot_id,),
            )
            counts.extend(
                ObservationCount(count, radio, name) for radio, name, count in rows
            )
    return counts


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
