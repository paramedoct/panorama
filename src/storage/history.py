"""Current boot observations and retained scan summaries."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import Literal

from model import BleAddressType, ble_address_type
from storage.database import REAL_SIGNAL_SCHEMA_VERSION, SCHEMA_VERSION
from storage.sqlite import connect_readonly


@dataclass(frozen=True)
class ObservationCount:
    count: int
    radio: Literal["ble", "classic", "wlan"]
    name: str | bytes
    rssi_dbm: int | None = None
    address_type: BleAddressType | None = None


def list_observation_counts(
    wlan_path: Path, bt_path: Path, boot_id: str
) -> list[ObservationCount]:
    counts: list[ObservationCount] = []
    if wlan_path.exists():
        with closing(connect_readonly(wlan_path)) as reader:
            rows = reader.execute(
                """
                WITH detections AS (
                    SELECT coalesce(nullif(n.ssid_bytes, X''), a.bssid) AS name,
                        s.id AS scan_id, s.started_elapsed_s,
                        CAST(round(max(r.signal_dbm)) AS INTEGER) AS rssi_dbm
                    FROM scan AS s
                    JOIN observation_record AS r ON r.scan_id = s.id
                    JOIN access_point AS a ON a.id = r.ap_id
                    JOIN observation_profile AS p ON p.id = r.profile_id
                    JOIN network_name AS n ON n.id = p.name_id
                    WHERE s.boot_id = ?
                    GROUP BY name, s.id
                ), ranked AS (
                    SELECT name, rssi_dbm, count(*) OVER (PARTITION BY name) AS count,
                        row_number() OVER (
                            PARTITION BY name
                            ORDER BY rssi_dbm IS NULL, started_elapsed_s DESC,
                                scan_id DESC
                        ) AS rank
                    FROM detections
                )
                SELECT name, count, rssi_dbm FROM ranked WHERE rank = 1
                """,
                (boot_id,),
            )
            counts.extend(
                ObservationCount(count, "wlan", name, rssi)
                for name, count, rssi in rows
            )
    if bt_path.exists():
        with closing(connect_readonly(bt_path)) as reader:
            rows = reader.execute(
                """
                WITH scans AS (SELECT id FROM scan WHERE boot_id = ?), detections AS (
                    SELECT 'ble' AS radio, o.address, o.address_type,
                        coalesce(nullif(n.name, ''), o.address) AS name,
                        o.rssi_dbm, o.received_elapsed_s, o.scan_id
                    FROM scans AS s JOIN observation AS o ON o.scan_id = s.id
                    LEFT JOIN advertised_name AS n USING (address, address_type)
                    UNION ALL
                    SELECT 'classic', o.address, NULL,
                        coalesce(nullif(n.name, ''), o.address),
                        o.rssi_dbm, o.received_elapsed_s, o.scan_id
                    FROM scans AS s JOIN classic_observation AS o ON o.scan_id = s.id
                    LEFT JOIN classic_name AS n USING (address)
                ), ranked AS (
                    SELECT radio, address, address_type, name, rssi_dbm,
                        count(*) OVER device AS count,
                        row_number() OVER (
                            device ORDER BY rssi_dbm IS NULL, received_elapsed_s DESC,
                                scan_id DESC
                        ) AS rank
                    FROM detections
                    WINDOW device AS (PARTITION BY radio, address, address_type)
                )
                SELECT radio, address, address_type, name, count, rssi_dbm
                FROM ranked WHERE rank = 1
                """,
                (boot_id,),
            )
            counts.extend(
                ObservationCount(
                    count,
                    radio,
                    name,
                    rssi,
                    address_type=ble_address_type(hci_type, address)
                    if hci_type is not None
                    else None,
                )
                for radio, address, hci_type, name, count, rssi in rows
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
        supported_versions = {schema_version}
        if schema_version == SCHEMA_VERSION:
            supported_versions.add(REAL_SIGNAL_SCHEMA_VERSION)
        if version not in supported_versions:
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
