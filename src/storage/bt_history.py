from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from storage.bt_database import read_ble_names
from storage.database import connect_readonly


@dataclass(frozen=True)
class BluetoothDevice:
    received_at: datetime
    scan_count: int
    address: str
    address_type: int | None
    name: str


@dataclass(frozen=True)
class BluetoothObservation:
    scan_id: int
    received_at: datetime
    address_type: int | None
    rssi_dbm: int | None
    data: bytes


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


def _has_classic_history(connection: sqlite3.Connection) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_schema "
            "WHERE name = 'classic_observation' AND type = 'table'"
        ).fetchone()
        is not None
    )


def list_bluetooth_devices(path: Path) -> list[BluetoothDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        connection.execute("BEGIN")
        devices = _list_ble_devices(connection)
        if not _has_classic_history(connection):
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


def list_bluetooth_observations(
    path: Path, address: str, address_type: int | None
) -> list[BluetoothObservation]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        connection.execute("BEGIN")
        query = """
            SELECT scan_id, received_at, address_type, rssi_dbm, advertising_data
            FROM observation
            WHERE address = ?
        """
        parameters: tuple[str | int, ...] = (address,)
        if address_type is not None:
            query += " AND address_type = ?"
            parameters += (address_type,)
        elif _has_classic_history(connection):
            query += """
                UNION ALL
                SELECT scan_id, received_at, NULL, rssi_dbm, inquiry_data
                FROM classic_observation
                WHERE address = ?
            """
            parameters += (address,)
        rows = connection.execute(
            query + " ORDER BY received_at DESC, scan_id DESC, address_type", parameters
        )
        return [
            BluetoothObservation(scan_id, datetime.fromisoformat(at), kind, rssi, data)
            for scan_id, at, kind, rssi, data in rows
        ]
