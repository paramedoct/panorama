from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from storage.ble_database import read_ble_names
from storage.database import connect_readonly


@dataclass(frozen=True)
class BluetoothDevice:
    received_at: datetime
    scan_count: int
    address: str
    address_type: int | None
    name: str


@dataclass(frozen=True)
class BleObservation:
    scan_id: int
    received_at: datetime
    rssi_dbm: int | None
    advertising_data: bytes


def _list_ble_devices(connection: sqlite3.Connection) -> list[BluetoothDevice]:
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
        BluetoothDevice(
            datetime.fromisoformat(at),
            count,
            address,
            kind,
            names.get((kind, address), ""),
        )
        for at, count, address, kind in rows
    ]


def list_ble_devices(path: Path) -> list[BluetoothDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        connection.execute("BEGIN")
        return _list_ble_devices(connection)


def list_bluetooth_devices(path: Path) -> list[BluetoothDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        connection.execute("BEGIN")
        devices = _list_ble_devices(connection)
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_schema "
                "WHERE name = 'classic_observation' AND type = 'table'"
            ).fetchone()
            is None
        ):
            return devices
        rows = connection.execute(
            """
            SELECT MAX(o.received_at), COUNT(*), o.address, COALESCE(n.name, '')
            FROM classic_observation AS o
            LEFT JOIN classic_name AS n ON n.address = o.address
            GROUP BY o.address, n.name
            ORDER BY o.address
            """
        )
        devices.extend(
            BluetoothDevice(datetime.fromisoformat(at), count, address, None, name)
            for at, count, address, name in rows
        )
        return sorted(devices, key=lambda device: device.received_at, reverse=True)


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
