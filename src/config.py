from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from storage.database import Layout

STATE_DIRECTORY = Path("/var/lib/panorama")
RUNTIME_DIRECTORY = Path("/run/panorama")
DATABASE_PATH = STATE_DIRECTORY / "db.sqlite3"
BLE_DATABASE_PATH = STATE_DIRECTORY / "ble.sqlite3"
STATUS_PATH = RUNTIME_DIRECTORY / "status.json"
BLE_STATUS_PATH = RUNTIME_DIRECTORY / "ble-status.json"


@dataclass(frozen=True)
class AppConfig:
    device: str = "wlan0"
    interval_s: int = 60
    timeout_s: int = 20
    database_path: Path = DATABASE_PATH
    database_layout: Layout = "single"


CONFIG = AppConfig()
