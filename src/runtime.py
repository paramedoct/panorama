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
from collection.collector import Collector, SystemClock, shutdown_signals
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
from system.service import notify_ready
from system.status import write_status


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
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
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
        with shutdown_signals(stop):
            if arguments.command == "indicate-status":
                indicate(arguments.status_path, stop)
            elif arguments.command == "collect-bt":
                BtCollector(
                    BT_DATABASE_PATH, stop, status_path=arguments.status_path
                ).run(ready=notify_ready)
            else:
                Collector(
                    CONFIG,
                    IwScanner(CONFIG.device),
                    arguments.status_path,
                    stop=stop,
                ).run()
        return 0
    except (
        OSError,
        RuntimeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as error:
        if arguments.command == "prepare-bt-adapter":
            now = SystemClock().timestamp()
            try:
                write_status(
                    BT_STATUS_PATH,
                    {
                        "device": "hci0",
                        "database_path": str(BT_DATABASE_PATH),
                        "running": False,
                        "last_error": str(error),
                        "last_error_at": now,
                        "updated_at": now,
                    },
                )
            except OSError as status_error:
                print(
                    f"error: cannot publish Bluetooth status: {status_error}",
                    file=sys.stderr,
                )
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
