from __future__ import annotations

import argparse
import logging
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from threading import Event

from collection.bt_collector import BtCollector
from collection.collector import Collector
from collection.scanner import IwScanner
from config import (
    BOOT_DATABASE_PATH,
    BT_DATABASE_PATH,
    BT_STATUS_PATH,
    CONFIG,
    WLAN_STATUS_PATH,
)
from storage.boots import read_boot_id, register_boot
from system.bluetooth import prepare_bt_adapter, restore_bt_adapter
from system.indicator import indicate
from system.interface import prepare_interface, restore_interface
from system.json_file import write_json
from system.lifecycle import SystemClock, shutdown_signals
from system.runtime_status import RuntimeStatus
from system.service import notify_ready


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m runtime")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("register-boot")
    collector = subparsers.add_parser("collect")
    collector.add_argument("--status-path", type=Path, default=WLAN_STATUS_PATH)
    bt_collector = subparsers.add_parser("collect-bt")
    bt_collector.add_argument("--status-path", type=Path, default=BT_STATUS_PATH)
    subparsers.add_parser("prepare-interface")
    subparsers.add_parser("restore-interface")
    subparsers.add_parser("prepare-bt-adapter")
    subparsers.add_parser("restore-bt-adapter")
    indicator = subparsers.add_parser("indicate-status")
    indicator.add_argument("--status-path", type=Path, default=WLAN_STATUS_PATH)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        if arguments.command == "register-boot":
            register_boot(BOOT_DATABASE_PATH, read_boot_id())
            return 0
        if arguments.command == "restore-interface":
            restore_interface()
            return 0
        if arguments.command == "prepare-interface":
            prepare_interface(CONFIG.device)
            return 0
        if arguments.command == "prepare-bt-adapter":
            prepare_bt_adapter()
            return 0
        if arguments.command == "restore-bt-adapter":
            restore_bt_adapter()
            return 0
        stop = Event()
        if arguments.command == "indicate-status":
            with shutdown_signals(stop):
                indicate(arguments.status_path, stop)
            return 0
        with shutdown_signals(stop):
            boot = register_boot(BOOT_DATABASE_PATH, read_boot_id())
            if arguments.command == "collect-bt":
                BtCollector(
                    BT_DATABASE_PATH, stop, status_path=arguments.status_path, boot=boot
                ).run(ready=notify_ready)
            else:
                Collector(
                    CONFIG,
                    IwScanner(CONFIG.device),
                    arguments.status_path,
                    stop=stop,
                    boot=boot,
                ).run()
        return 0
    except (
        OSError,
        RuntimeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as error:
        if arguments.command == "prepare-bt-adapter":
            now = SystemClock().monotonic_ms() // 1_000
            try:
                status: RuntimeStatus = {
                    "device": "hci0",
                    "database_path": str(BT_DATABASE_PATH),
                    "running": False,
                    "last_error": str(error),
                    "boot_id": read_boot_id(),
                    "last_error_elapsed_s": now,
                    "updated_elapsed_s": now,
                }
                write_json(BT_STATUS_PATH, status)
            except OSError as status_error:
                print(
                    f"error: cannot publish Bluetooth status: {status_error}",
                    file=sys.stderr,
                )
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
