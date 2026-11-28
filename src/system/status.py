from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import cast

from bt.database import SCHEMA_VERSION as BT_SCHEMA_VERSION
from config import AppConfig
from model import format_elapsed
from storage.history import summarize
from system import service
from system.runtime_status import read_runtime_status
from wlan.database import READABLE_SCHEMA_VERSIONS


def existing_parent(path: Path) -> Path:
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return parent


def _storage_status(path: Path) -> dict[str, int]:
    files = [path, Path(str(path) + "-wal"), Path(str(path) + "-shm")]
    return {
        "used_bytes": sum(file.stat().st_size for file in files if file.exists()),
        "free_bytes": shutil.disk_usage(existing_parent(path)).free,
    }


def _read_runtime(database_path: Path, status_path: Path) -> dict[str, object]:
    try:
        runtime = read_runtime_status(status_path)
    except (OSError, ValueError):
        return {}
    if runtime is None or runtime.get("database_path") != str(database_path):
        return {}
    return runtime


def _last_scan(
    history: dict[str, object], runtime: dict[str, object]
) -> dict[str, object] | None:
    scan = history.get("last_scan")
    if not isinstance(scan, dict):
        return None
    result: dict[str, object] = {
        "boot_id": scan["boot_id"],
        "boot_number": scan["boot_number"],
        "elapsed_s": scan["elapsed_s"],
        "status": scan["status"],
    }
    observations = runtime.get("last_observation_count")
    if (
        runtime.get("last_scan_id") == scan["id"]
        and runtime.get("boot_id") == scan["boot_id"]
        and type(observations) is int
    ):
        result["observations"] = observations
    return result


def _scan_time(scan: dict[str, object]) -> str:
    boot = scan["boot_number"]
    elapsed = cast(int, scan["elapsed_s"])
    return f"boot {boot}, {format_elapsed(elapsed)}"


def _format_bytes(value: int) -> str:
    amount = float(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{value} B" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    raise AssertionError("unreachable")


def _print_status(payload: dict[str, object]) -> None:
    print(f"service: {payload['service']}")
    last_scan = payload["last_scan"]
    if isinstance(last_scan, dict):
        observations = last_scan.get("observations")
        if last_scan["status"] == "success":
            result = (
                f"{observations} observations"
                if type(observations) is int
                else "success"
            )
        else:
            result = "1 failed"
        print(f"scan: {_scan_time(last_scan)}, {result}")
    else:
        print("scan: unavailable")
    log = payload["log"]
    if isinstance(log, dict):
        print(f"log: {log['successful']} successful, {log['failed']} failed")
    else:
        print("log: unavailable")
    storage = payload["storage"]
    assert isinstance(storage, dict)
    storage_values = cast(dict[str, int], storage)
    print(
        f"storage: {_format_bytes(storage_values['used_bytes'])} used, "
        f"{_format_bytes(storage_values['free_bytes'])} free"
    )


def show_status(config: AppConfig, status_path: Path, as_json: bool) -> int:
    runtime = _read_runtime(config.database_path, status_path)
    history = summarize(config.database_path, schema_versions=READABLE_SCHEMA_VERSIONS)
    service_state = service.service_status(service.WLAN_SERVICE_NAME)
    summary: dict[str, object] = {
        "service": service_state.get("ActiveState") or "unknown",
        "last_scan": _last_scan(history, runtime),
        "log": {
            "successful": history.get("successful_scans"),
            "failed": history.get("failed_scans"),
        }
        if history.get("available") is True
        else None,
        "storage": _storage_status(config.database_path),
    }
    if as_json:
        print(json.dumps(summary, sort_keys=True))
    else:
        _print_status(summary)
    return 0


def show_bt_status(database_path: Path, status_path: Path, as_json: bool) -> int:
    runtime = _read_runtime(database_path, status_path)
    service_state = service.service_status(service.BT_SERVICE_NAME)
    active = service_state.get("ActiveState") or "unknown"
    history = summarize(database_path, schema_versions=(BT_SCHEMA_VERSION,))
    scan = _last_scan(history, runtime)
    stored_error = history.get("last_error")
    error = runtime.get("last_error") or (
        stored_error["error"] if isinstance(stored_error, dict) else None
    )
    if as_json:
        print(
            json.dumps(
                {"service": active, "last_scan": scan, "last_error": error},
                sort_keys=True,
            )
        )
        return 0

    print(f"service: {active}")
    if scan is None:
        print("scan: unavailable")
    else:
        observations = scan.get("observations")
        result = (
            f"{observations} observations"
            if type(observations) is int and scan["status"] == "success"
            else scan["status"]
        )
        print(f"scan: {_scan_time(scan)}, {result}")
    if error:
        print(f"last error: {error}")
    return 0
