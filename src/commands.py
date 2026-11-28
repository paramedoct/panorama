from __future__ import annotations

import argparse
import re
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from config import (
    BOOT_DATABASE_PATH,
    BT_DATABASE_PATH,
    BT_STATUS_PATH,
    CONFIG,
    WLAN_STATUS_PATH,
)
from heatmap import open_heatmap, write_heatmap
from model import format_elapsed
from storage.backup import send_all_backup, send_backup, send_file
from storage.bt_history import (
    list_bluetooth_devices,
    list_bluetooth_observations,
)
from storage.history import list_ssids
from system.service import ServiceAction, control_services
from system.status import show_bt_status, show_status

_ADDRESS_TYPES = {
    "public": 0,
    "random": 1,
    "public-identity": 2,
    "random-identity": 3,
}
_ADDRESS_TYPE_LABELS = {value: label for label, value in _ADDRESS_TYPES.items()}
_RADIOS = ("wlan", "bt")
_SERVICE_COMMANDS: dict[ServiceAction, str] = {
    "start": "start all Panorama services",
    "stop": "stop all Panorama services",
    "enable": "enable all Panorama services at boot",
    "disable": "disable automatic startup of all Panorama services",
}


def _bt_address(value: str) -> str:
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
    for action, help_text in _SERVICE_COMMANDS.items():
        subparsers.add_parser(action, help=help_text, description=help_text)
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
        help="send the boot registry and existing radio stores in one archive",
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
            "List observed SSIDs with detection counts, boot numbers, "
            "and elapsed times."
        ),
    )
    bt = log.add_parser(
        "bt",
        help="show Classic and BLE observation history",
        description="List Classic and BLE devices. Use --address for per-scan history.",
    )
    bt.add_argument("--address", type=_bt_address, metavar="AA:BB:CC:DD:EE:FF")
    bt.add_argument(
        "--address-type",
        type=_ble_address_type,
        metavar="TYPE",
        help=(
            "filter by BLE address type with --address "
            "(public, random, public-identity, random-identity, or 0-255)"
        ),
    )

    heatmap = subparsers.add_parser(
        "heatmap", help="render Wi-Fi, BLE and Classic observations as a PNG"
    )
    heatmap.add_argument(
        "--boots",
        type=int,
        default=10,
        help="maximum number of recent boots to show (default: 10)",
    )
    heatmap.add_argument(
        "--output",
        type=Path,
        default=Path("heatmap.png"),
        help="output PNG path (default: heatmap.png)",
    )
    heatmap.add_argument(
        "--send",
        action="store_true",
        help="send the PNG over ZMODEM instead of opening it",
    )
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


def _bt_labels(address_type: int | None) -> tuple[str, str]:
    if address_type is None:
        return "classic", "-"
    return "ble", _ADDRESS_TYPE_LABELS.get(address_type, str(address_type))


def _show_bt_observations(address: str, address_type: int | None) -> int:
    observations = list_bluetooth_observations(BT_DATABASE_PATH, address, address_type)
    if not observations:
        print("No Bluetooth observations found.")
        return 0
    print(
        f"{'BOOT':>7}  {'ELAPSED':>10}  {'SCAN':>7}  {'TRANSPORT':<9}  "
        f"{'TYPE':<15}  {'RSSI (dBm)':>10}  DATA (HEX)"
    )
    for observation in observations:
        at = format_elapsed(observation.elapsed_s)
        transport, label = _bt_labels(observation.address_type)
        rssi = str(observation.rssi_dbm) if observation.rssi_dbm is not None else ""
        print(
            f"{observation.boot_number:>7}  {at:>10}  {observation.scan_id:>7}  "
            f"{transport:<9}  {label:<15}  "
            f"{rssi:>10}  {observation.data.hex()}"
        )
    return 0


def _show_bluetooth() -> int:
    devices = list_bluetooth_devices(BT_DATABASE_PATH)
    if not devices:
        print("No Bluetooth devices observed.")
        return 0
    print(
        f"{'BOOT':>7}  {'ELAPSED':>10}  {'SCANS':>7}  {'ADDRESS':<17}  "
        f"{'TRANSPORT':<9}  {'TYPE':<15}  NAME"
    )
    for device in devices:
        at = format_elapsed(device.elapsed_s)
        transport, label = _bt_labels(device.address_type)
        print(
            f"{device.boot_number:>7}  {at:>10}  {device.scan_count:>7}  "
            f"{device.address:<17}  "
            f"{transport:<9}  {label:<15}  {_printable(device.name)}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if (
        arguments.command == "log"
        and arguments.radio == "bt"
        and arguments.address is None
        and arguments.address_type is not None
    ):
        parser.error("log bt --address-type requires --address")
    try:
        if arguments.command in _SERVICE_COMMANDS:
            return control_services(arguments.command)
        config = CONFIG
        if arguments.command == "heatmap":
            output = arguments.output.absolute()
            try:
                write_heatmap(
                    config.database_path,
                    BT_DATABASE_PATH,
                    BOOT_DATABASE_PATH,
                    output,
                    limit=arguments.boots,
                )
            except ValueError as error:
                parser.error(str(error))
            if arguments.send:
                return send_file(output)
            print(output)
            open_heatmap(output)
            return 0
        if arguments.command == "backup":
            if arguments.all:
                return send_all_backup(
                    config.database_path, BT_DATABASE_PATH, BOOT_DATABASE_PATH
                )
            if arguments.radio == "bt":
                return send_backup(BT_DATABASE_PATH)
            return send_backup(config.database_path)
        if arguments.command == "log":
            if arguments.radio == "bt":
                if arguments.address is not None:
                    return _show_bt_observations(
                        arguments.address, arguments.address_type
                    )
                return _show_bluetooth()
            rows = list_ssids(config.database_path)
            if not rows:
                print("No SSIDs observed.")
                return 0
            times = [format_elapsed(row.elapsed_s) for row in rows]
            width = max(len("ELAPSED"), *(len(at) for at in times))
            boot_width = max(len("BOOT"), *(len(str(row.boot_number)) for row in rows))
            count_width = max(
                len("COUNT"), *(len(str(row.detection_count)) for row in rows)
            )
            print(
                f"{'BOOT':>{boot_width}}  {'ELAPSED':>{width}}  "
                f"{'COUNT':>{count_width}}  SSID"
            )
            for row, at in zip(rows, times, strict=True):
                print(
                    f"{row.boot_number:>{boot_width}}  {at:>{width}}  "
                    f"{row.detection_count:>{count_width}}  "
                    f"{_ssid_label(row.ssid_bytes)}"
                )
            return 0
        if arguments.radio == "bt":
            return show_bt_status(
                BT_DATABASE_PATH,
                arguments.status_path or BT_STATUS_PATH,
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
