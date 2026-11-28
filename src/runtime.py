from __future__ import annotations

import argparse
import logging
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Event

from config import (
    BOOT_DATABASE_PATH,
    BT_DATABASE_PATH,
    BT_STATUS_PATH,
    WLAN_STATUS_PATH,
)
from model import Boot
from radio.bt.adapter import prepare_bt_adapter, restore_bt_adapter
from radio.bt.collector import BtCollector
from radio.wlan.collector import Collector
from radio.wlan.config import WLAN_CONFIG
from radio.wlan.interface import prepare_interface, restore_interface
from radio.wlan.scanner import IwScanner
from storage.boots import read_boot_id, register_boot
from system.indicator import indicate
from system.json_file import write_json
from system.lifecycle import SystemClock, shutdown_signals
from system.runtime_status import RuntimeStatus
from system.service import notify_ready

_COMMAND_ERRORS = (OSError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m runtime")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("register-boot").set_defaults(
        handler=lambda _: _register_current_boot()
    )
    collector = subparsers.add_parser("collect")
    collector.add_argument("--status-path", type=Path, default=WLAN_STATUS_PATH)
    collector.set_defaults(handler=_collect_wlan)
    bt_collector = subparsers.add_parser("collect-bt")
    bt_collector.add_argument("--status-path", type=Path, default=BT_STATUS_PATH)
    bt_collector.set_defaults(handler=_collect_bt)
    subparsers.add_parser("prepare-interface").set_defaults(
        handler=lambda _: prepare_interface(WLAN_CONFIG.device)
    )
    subparsers.add_parser("restore-interface").set_defaults(
        handler=lambda _: restore_interface()
    )
    subparsers.add_parser("prepare-bt-adapter").set_defaults(handler=_prepare_bluetooth)
    subparsers.add_parser("restore-bt-adapter").set_defaults(
        handler=lambda _: restore_bt_adapter()
    )
    indicator = subparsers.add_parser("indicate-status")
    indicator.add_argument(
        "--wlan-status-path", "--status-path", type=Path, default=WLAN_STATUS_PATH
    )
    indicator.add_argument("--bt-status-path", type=Path, default=BT_STATUS_PATH)
    indicator.set_defaults(handler=_indicate_status)
    return parser


def _register_current_boot() -> Boot:
    return register_boot(BOOT_DATABASE_PATH, read_boot_id())


def _collect_wlan(arguments: argparse.Namespace) -> None:
    stop = Event()
    with shutdown_signals(stop):
        boot = _register_current_boot()
        Collector(
            WLAN_CONFIG,
            IwScanner(WLAN_CONFIG.device),
            arguments.status_path,
            stop=stop,
            boot=boot,
        ).run()


def _collect_bt(arguments: argparse.Namespace) -> None:
    stop = Event()
    with shutdown_signals(stop):
        boot = _register_current_boot()
        BtCollector(
            BT_DATABASE_PATH, stop, status_path=arguments.status_path, boot=boot
        ).run(ready=notify_ready)


def _indicate_status(arguments: argparse.Namespace) -> None:
    stop = Event()
    with shutdown_signals(stop):
        indicate(arguments.wlan_status_path, arguments.bt_status_path, stop)


def _prepare_bluetooth(_: argparse.Namespace) -> None:
    try:
        prepare_bt_adapter()
    except _COMMAND_ERRORS as error:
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
        raise


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], object] = arguments.handler
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        handler(arguments)
    except _COMMAND_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
