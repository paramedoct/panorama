from __future__ import annotations

import argparse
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
from storage.backup import send_all_backup, send_backup, send_file
from storage.boots import read_boot_id
from storage.history import list_observation_counts
from system.service import ServiceAction, control_services
from system.status import show_bt_status, show_status

_RADIOS = ("wlan", "bt")
_SERVICE_COMMANDS: dict[ServiceAction, str] = {
    "start": "start all Panorama services",
    "stop": "stop all Panorama services",
    "enable": "enable all Panorama services at boot",
    "disable": "disable automatic startup of all Panorama services",
}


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

    subparsers.add_parser(
        "log",
        help="list observations from the current boot by signal strength",
        description=(
            "List Wi-Fi, BLE, and Classic observations from the current boot, "
            "ordered by the latest measured RSSI in dBm."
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


def _observation_name(name: str | bytes) -> str:
    if isinstance(name, str):
        return _printable(name)
    try:
        decoded = name.decode("utf-8")
    except UnicodeDecodeError:
        return f"<hex:{name.hex()}>"
    return _printable(decoded)


def _show_observation_counts(wlan_path: Path, bt_path: Path) -> int:
    rows = list_observation_counts(wlan_path, bt_path, read_boot_id())
    if not rows:
        print("No observations for the current boot.")
        return 0
    rows.sort(
        key=lambda row: (
            row.rssi_dbm is None,
            -(row.rssi_dbm or 0),
            row.radio,
            _observation_name(row.name),
        )
    )
    readings = ["-" if row.rssi_dbm is None else str(row.rssi_dbm) for row in rows]
    count_width = max(len("COUNT"), len(str(max(row.count for row in rows))))
    rssi_width = max(len("RSSI"), max(map(len, readings)))
    print(f"{'COUNT':>{count_width}}  {'TYPE':<7}  {'RSSI':>{rssi_width}}  NAME")
    for row, rssi in zip(rows, readings, strict=True):
        print(
            f"{row.count:>{count_width}}  {row.radio:<7}  {rssi:>{rssi_width}}  "
            f"{_observation_name(row.name)}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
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
            return _show_observation_counts(config.database_path, BT_DATABASE_PATH)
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
