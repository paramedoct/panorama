from __future__ import annotations

import json
from pathlib import Path
from typing import Required, TypedDict, cast

from model import ScanStatus


class RuntimeStatus(TypedDict, total=False):
    boot_id: Required[str]
    database_path: Required[str]
    device: Required[str]
    running: Required[bool]
    boot_number: int
    pid: int
    invocation_id: str | None
    started_elapsed_s: int
    updated_elapsed_s: int
    stale_after_s: int
    last_result_success: bool | None
    last_result_elapsed_s: int | None
    successful_scans: int
    failed_scans: int
    skipped_periods: int
    last_scan_id: int | None
    last_scan_elapsed_s: int | None
    last_scan_status: ScanStatus | None
    last_observation_count: int | None
    last_commit_elapsed_s: int | None
    last_error: str | None
    last_error_elapsed_s: int | None
    storage_metrics: dict[str, object]


def read_runtime_status(path: Path) -> dict[str, object] | None:
    value: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        return None
    return cast(dict[str, object], value)
