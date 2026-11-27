from __future__ import annotations

import argparse
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from config import CONFIG, STATUS_PATH
from storage.backup import send_backup
from storage.history import list_ssids
from system.diagnostics import diagnose
from system.status import show_status


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="survey-802.11")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "diagnose", "backup", "history"):
        subparsers.add_parser(name)
    subparsers.choices["history"].description = (
        "List observed SSIDs with detection counts by scan and latest observation "
        "time, newest first (UTC)."
    )
    subparsers.choices["status"].add_argument(
        "--status-path", type=Path, default=STATUS_PATH
    )
    subparsers.choices["status"].add_argument("--json", action="store_true")
    return parser


def _ssid_label(raw: bytes | None) -> str:
    if raw is None:
        return "<unknown>"
    if not raw:
        return "<hidden>"
    try:
        label = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"<hex:{raw.hex()}>"
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in label
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        config = CONFIG
        if arguments.command == "backup":
            return send_backup(config.database_path, layout=config.database_layout)
        if arguments.command == "history":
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
        if arguments.command == "status":
            return show_status(config, arguments.status_path, arguments.json)
        return diagnose(config)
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
