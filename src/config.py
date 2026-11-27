from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from storage.database import Layout

DATABASE_PATH = Path("/var/lib/survey-802.11/db.sqlite3")
BLE_DATABASE_PATH = Path("/var/lib/survey-802.11/ble.sqlite3")
STATUS_PATH = Path("/run/survey-802.11/status.json")
BLE_STATUS_PATH = Path("/run/survey-802.11/ble-status.json")


@dataclass(frozen=True)
class AppConfig:
    device: str = "wlan0"
    interval_s: int = 60
    timeout_s: int = 20
    database_path: Path = DATABASE_PATH
    database_layout: Layout = "single"


CONFIG = AppConfig()
