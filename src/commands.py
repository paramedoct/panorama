from __future__ import annotations

import argparse
import re
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from config import BLE_DATABASE_PATH, CONFIG, STATUS_PATH
from storage.backup import send_all_backup, send_backup
from storage.ble_history import list_ble_devices, list_ble_observations
from storage.history import list_ssids
from system.status import show_status

_ADDRESS_TYPES = {
    "public": 0,
    "random": 1,
    "public-identity": 2,
    "random-identity": 3,
}
_ADDRESS_TYPE_LABELS = {value: label for label, value in _ADDRESS_TYPES.items()}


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
    parser = argparse.ArgumentParser(prog="survey-802.11")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "backup", "log"):
        subparsers.add_parser(name)
    subparsers.choices["backup"].add_argument(
        "--all",
        action="store_true",
        help="send existing Wi-Fi and BLE stores in one archive",
    )
    subparsers.choices["log"].description = (
        "List observed SSIDs with detection counts by scan and latest observation "
        "time, newest first (UTC)."
    )
    log = subparsers.choices["log"].add_subparsers(dest="log_kind")
    ble = log.add_parser("ble", help="show BLE observation history")
    ble.description = "Show BLE devices or, with both filters, per-scan observations."
    ble.add_argument("--address", type=_ble_address, metavar="AA:BB:CC:DD:EE:FF")
    ble.add_argument(
        "--address-type",
        type=_ble_address_type,
        metavar="TYPE",
        help="public, random, public-identity, random-identity, or 0-255",
    )
    subparsers.choices["status"].add_argument(
        "--status-path", type=Path, default=STATUS_PATH
    )
    subparsers.choices["status"].add_argument("--json", action="store_true")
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
        label = _ADDRESS_TYPE_LABELS.get(device.address_type, str(device.address_type))
        print(
            f"{at:<32}  {device.scan_count:>7}  {device.address:<17}  {label:<15}  "
            f"{_printable(device.name)}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if (
        arguments.command == "log"
        and arguments.log_kind == "ble"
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
            return send_backup(config.database_path, layout=config.database_layout)
        if arguments.command == "log":
            if arguments.log_kind == "ble":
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
        return show_status(config, arguments.status_path, arguments.json)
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
