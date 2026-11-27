from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from storage.ble_database import read_ble_names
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


def list_ble_devices(path: Path) -> list[BleDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        connection.execute("BEGIN")
        names = read_ble_names(connection)
        rows = connection.execute(
            """
            SELECT MAX(received_at) AS received_at, COUNT(*), address, address_type
            FROM observation
            GROUP BY address_type, address
            ORDER BY received_at DESC, address_type, address
            """
        )
        return [
            BleDevice(
                datetime.fromisoformat(at),
                count,
                address,
                kind,
                names.get((kind, address), ""),
            )
            for at, count, address, kind in rows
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
