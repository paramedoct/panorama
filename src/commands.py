from __future__ import annotations

import argparse
import re
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from config import BLE_DATABASE_PATH, BLE_STATUS_PATH, CONFIG, WLAN_STATUS_PATH
from storage.backup import send_all_backup, send_backup
from storage.ble_history import (
    list_ble_devices,
    list_ble_observations,
    list_bluetooth_devices,
)
from storage.history import list_ssids
from system.status import show_ble_status, show_status

_ADDRESS_TYPES = {
    "public": 0,
    "random": 1,
    "public-identity": 2,
    "random-identity": 3,
}
_ADDRESS_TYPE_LABELS = {value: label for label, value in _ADDRESS_TYPES.items()}
_RADIOS = ("wlan", "ble")


def _ble_address(value: str) -> str:
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", value):
        raise argparse.ArgumentTypeError(
            "expected a Bluetooth address (AA:BB:CC:DD:EE:FF)"
        )
    return value.upper()


def _ble_address_type(value: str) -> int:
    if value in _ADDRESS_TYPES:
        return _ADDRESS_TYPES[value]
    if value.isascii() and value.isdecimal() and len(value) <= 3 and int(value) <= 255:
        return int(value)
    raise argparse.ArgumentTypeError(
        "expected a named address type or a value from 0 to 255"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="panorama")
    subparsers = parser.add_subparsers(dest="command", required=True)
    status = subparsers.add_parser("status", help="show service status")
    status.add_argument(
        "radio", choices=_RADIOS, nargs="?", help="collector to show (default: wlan)"
    )
    status.add_argument("--status-path", type=Path)
    status.add_argument("--json", action="store_true")

    backup = subparsers.add_parser("backup", help="send a database snapshot")
    scope = backup.add_mutually_exclusive_group()
    scope.add_argument(
        "radio", choices=_RADIOS, nargs="?", help="store to send (default: wlan)"
    )
    scope.add_argument(
        "--all",
        action="store_true",
        help="send existing WLAN and Bluetooth stores in one archive",
    )

    history = subparsers.add_parser(
        "log",
        help="show observations",
        description="Show observation history (default: wlan).",
    )
    log = history.add_subparsers(dest="radio")
    log.add_parser(
        "wlan",
        help="show WLAN observation history",
        description=(
            "List observed SSIDs with detection counts by scan and latest observation "
            "time, newest first (UTC)."
        ),
    )
    ble = log.add_parser("ble", help="show BLE observation history")
    ble.description = "Show BLE devices or, with both filters, per-scan observations."
    ble.add_argument("--address", type=_ble_address, metavar="AA:BB:CC:DD:EE:FF")
    ble.add_argument(
        "--address-type",
        type=_ble_address_type,
        metavar="TYPE",
        help="public, random, public-identity, random-identity, or 0-255",
    )
    log.add_parser("bluetooth", help="list Classic and BLE devices together")
    return parser


def _printable(label: str) -> str:
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in label
    )


def _ssid_label(raw: bytes | None) -> str:
    if raw is None:
        return "<unknown>"
    if not raw:
        return "<hidden>"
    try:
        label = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"<hex:{raw.hex()}>"
    return _printable(label)


def _show_ble(address: str | None, address_type: int | None) -> int:
    if address is not None and address_type is not None:
        observations = list_ble_observations(BLE_DATABASE_PATH, address, address_type)
        if not observations:
            print("No BLE observations found.")
            return 0
        print(f"{'RECEIVED AT (UTC)':<32}  {'SCAN':>7}  {'RSSI (dBm)':>10}  DATA (HEX)")
        for observation in observations:
            at = observation.received_at.isoformat(sep=" ", timespec="microseconds")
            rssi = str(observation.rssi_dbm) if observation.rssi_dbm is not None else ""
            print(
                f"{at:<32}  {observation.scan_id:>7}  {rssi:>10}  "
                f"{observation.advertising_data.hex()}"
            )
        return 0
    devices = list_ble_devices(BLE_DATABASE_PATH)
    if not devices:
        print("No BLE devices observed.")
        return 0
    print(
        f"{'RECEIVED AT (UTC)':<32}  {'SCANS':>7}  {'ADDRESS':<17}  {'TYPE':<15}  NAME"
    )
    for device in devices:
        at = device.received_at.isoformat(sep=" ", timespec="microseconds")
        kind = device.address_type
        label = (
            _ADDRESS_TYPE_LABELS[kind] if kind in _ADDRESS_TYPE_LABELS else str(kind)
        )
        print(
            f"{at:<32}  {device.scan_count:>7}  {device.address:<17}  {label:<15}  "
            f"{_printable(device.name)}"
        )
    return 0


def _show_bluetooth() -> int:
    devices = list_bluetooth_devices(BLE_DATABASE_PATH)
    if not devices:
        print("No Bluetooth devices observed.")
        return 0
    print(
        f"{'RECEIVED AT (UTC)':<32}  {'SCANS':>7}  {'ADDRESS':<17}  "
        f"{'TRANSPORT':<9}  {'TYPE':<15}  NAME"
    )
    for device in devices:
        at = device.received_at.isoformat(sep=" ", timespec="microseconds")
        kind = device.address_type
        transport = "classic" if kind is None else "ble"
        label = "-" if kind is None else _ADDRESS_TYPE_LABELS.get(kind, str(kind))
        print(
            f"{at:<32}  {device.scan_count:>7}  {device.address:<17}  "
            f"{transport:<9}  {label:<15}  {_printable(device.name)}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if (
        arguments.command == "log"
        and arguments.radio == "ble"
        and (arguments.address is None) != (arguments.address_type is None)
    ):
        parser.error("log ble requires --address and --address-type together")
    try:
        config = CONFIG
        if arguments.command == "backup":
            if arguments.all:
                return send_all_backup(
                    config.database_path,
                    BLE_DATABASE_PATH,
                    layout=config.database_layout,
                )
            if arguments.radio == "ble":
                return send_backup(BLE_DATABASE_PATH)
            return send_backup(config.database_path, layout=config.database_layout)
        if arguments.command == "log":
            if arguments.radio == "bluetooth":
                return _show_bluetooth()
            if arguments.radio == "ble":
                return _show_ble(arguments.address, arguments.address_type)
            rows = list_ssids(config.database_path, config.database_layout)
            if not rows:
                print("No SSIDs observed.")
                return 0
            dates = [row.updated_at.isoformat(sep=" ") for row in rows]
            width = max(len("UPDATED AT (UTC)"), *(len(date) for date in dates))
            count_width = max(
                len("COUNT"), *(len(str(row.detection_count)) for row in rows)
            )
            print(f"{'UPDATED AT (UTC)':<{width}}  {'COUNT':>{count_width}}  SSID")
            for row, date in zip(rows, dates, strict=True):
                print(
                    f"{date:<{width}}  {row.detection_count:>{count_width}}  "
                    f"{_ssid_label(row.ssid_bytes)}"
                )
            return 0
        if arguments.radio == "ble":
            return show_ble_status(
                BLE_DATABASE_PATH,
                arguments.status_path or BLE_STATUS_PATH,
                arguments.json,
            )
        return show_status(
            config, arguments.status_path or WLAN_STATUS_PATH, arguments.json
        )
    except (
        OSError,
        RuntimeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
