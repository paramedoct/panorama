from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from storage.database import Layout

STATE_DIRECTORY = Path("/var/lib/panorama")
RUNTIME_DIRECTORY = Path("/run/panorama")
BOOT_DATABASE_PATH = STATE_DIRECTORY / "boots.sqlite3"
WLAN_DATABASE_PATH = STATE_DIRECTORY / "wlan.sqlite3"
BT_DATABASE_PATH = STATE_DIRECTORY / "bt.sqlite3"
WLAN_STATUS_PATH = RUNTIME_DIRECTORY / "wlan-status.json"
BT_STATUS_PATH = RUNTIME_DIRECTORY / "bt-status.json"


@dataclass(frozen=True)
class AppConfig:
    device: str = "wlan0"
    interval_s: int = 60
    timeout_s: int = 20
    database_path: Path = WLAN_DATABASE_PATH
    database_layout: Layout = "single"


CONFIG = AppConfig()
