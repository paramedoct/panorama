from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from storage.database import connect_readonly


@dataclass(frozen=True)
class BleDevice:
    received_at: datetime
    scan_count: int
    address: str
    address_type: int
    name: str


@dataclass(frozen=True)
class BleObservation:
    scan_id: int
    received_at: datetime
    rssi_dbm: int | None
    advertising_data: bytes


def _local_name(data: bytes) -> str:
    shortened = b""
    offset = 0
    while offset < len(data):
        length = data[offset]
        end = offset + 1 + length
        if length == 0 or end > len(data):
            break
        name = data[offset + 2 : end]
        if data[offset + 1] == 0x09 and name:
            return name.decode("utf-8", errors="replace")
        if data[offset + 1] == 0x08:
            shortened = name
        offset = end
    return shortened.decode("utf-8", errors="replace")


def list_ble_devices(path: Path) -> list[BleDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        rows = connection.execute(
            """
            WITH devices AS (
                SELECT address_type, address, MAX(received_at) AS received_at,
                       COUNT(*) AS scan_count
                FROM observation
                GROUP BY address_type, address
            )
            SELECT received_at, scan_count, address, address_type, (
                SELECT advertising_data FROM observation
                WHERE observation.address_type = devices.address_type
                  AND observation.address = devices.address
                  AND observation.received_at = devices.received_at
                ORDER BY scan_id DESC LIMIT 1
            )
            FROM devices
            ORDER BY received_at DESC, address_type, address
            """
        )
        return [
            BleDevice(
                datetime.fromisoformat(at), count, address, kind, _local_name(data)
            )
            for at, count, address, kind, data in rows
        ]


def list_ble_observations(
    path: Path, address: str, address_type: int
) -> list[BleObservation]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        rows = connection.execute(
            """
            SELECT scan_id, received_at, rssi_dbm, advertising_data
            FROM observation
            WHERE address_type = ? AND address = ?
            ORDER BY received_at DESC, scan_id DESC
            """,
            (address_type, address),
        )
        return [
            BleObservation(scan_id, datetime.fromisoformat(at), rssi, data)
            for scan_id, at, rssi, data in rows
        ]
