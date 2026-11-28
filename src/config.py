from __future__ import annotations

from pathlib import Path

STATE_DIRECTORY = Path("/var/lib/panorama")
RUNTIME_DIRECTORY = Path("/run/panorama")
BOOT_DATABASE_PATH = STATE_DIRECTORY / "boots.sqlite3"
WLAN_DATABASE_PATH = STATE_DIRECTORY / "wlan.sqlite3"
BT_DATABASE_PATH = STATE_DIRECTORY / "bt.sqlite3"
WLAN_STATUS_PATH = RUNTIME_DIRECTORY / "wlan-status.json"
BT_STATUS_PATH = RUNTIME_DIRECTORY / "bt-status.json"
