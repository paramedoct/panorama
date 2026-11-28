from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from storage.database import connect_readonly


@dataclass(frozen=True)
class BluetoothDevice:
    boot_number: int
    elapsed_s: int
    scan_count: int
    address: str
    address_type: int | None
    name: str


@dataclass(frozen=True)
class BluetoothObservation:
    scan_id: int
    boot_number: int
    elapsed_s: int
    address_type: int | None
    rssi_dbm: int | None
    data: bytes


def list_bluetooth_devices(path: Path) -> list[BluetoothDevice]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        rows = connection.execute(
            """
            WITH observations AS (
                SELECT o.scan_id, o.received_elapsed_s, o.address, o.address_type,
                    coalesce(n.name, '') AS name
                FROM observation AS o
                LEFT JOIN advertised_name AS n USING (address, address_type)
                UNION ALL
                SELECT o.scan_id, o.received_elapsed_s, o.address, NULL,
                    coalesce(n.name, '')
                FROM classic_observation AS o
                LEFT JOIN classic_name AS n USING (address)
            ),
            ranked AS (
                SELECT b.boot_number, o.*,
                    count(*) OVER (PARTITION BY o.address_type, o.address) AS scans,
                    row_number() OVER (
                        PARTITION BY o.address_type, o.address
                        ORDER BY b.boot_number DESC, o.received_elapsed_s DESC,
                                 o.scan_id DESC
                    ) AS rank
                FROM observations AS o
                JOIN scan AS s ON s.id = o.scan_id
                JOIN boot AS b ON b.boot_id = s.boot_id
            )
            SELECT boot_number, received_elapsed_s, scans, address, address_type, name
            FROM ranked WHERE rank = 1
            ORDER BY boot_number DESC, received_elapsed_s DESC, address_type, address
            """
        )
        return [
            BluetoothDevice(boot, at, count, address, kind, name)
            for boot, at, count, address, kind, name in rows
        ]


def list_bluetooth_observations(
    path: Path, address: str, address_type: int | None
) -> list[BluetoothObservation]:
    if not path.exists():
        return []
    with closing(connect_readonly(path)) as connection:
        rows = connection.execute(
            """
            WITH observations AS (
                SELECT scan_id, received_elapsed_s, address_type, rssi_dbm,
                    advertising_data AS data
                FROM observation
                WHERE address = ? AND (? IS NULL OR address_type = ?)
                UNION ALL
                SELECT scan_id, received_elapsed_s, NULL, rssi_dbm, inquiry_data
                FROM classic_observation
                WHERE address = ? AND ? IS NULL
            )
            SELECT o.scan_id, b.boot_number, o.received_elapsed_s, o.address_type,
                o.rssi_dbm, o.data
            FROM observations AS o
            JOIN scan AS s ON s.id = o.scan_id
            JOIN boot AS b ON b.boot_id = s.boot_id
            ORDER BY b.boot_number DESC, o.received_elapsed_s DESC,
                o.scan_id DESC, o.address_type
            """,
            (address, address_type, address_type, address, address_type),
        )
        return [
            BluetoothObservation(scan_id, boot, at, kind, rssi, data)
            for scan_id, boot, at, kind, rssi, data in rows
        ]
