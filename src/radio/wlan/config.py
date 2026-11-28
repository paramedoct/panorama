from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from config import WLAN_DATABASE_PATH


@dataclass(frozen=True)
class WlanConfig:
    device: str = "wlan0"
    interval_s: int = 60
    timeout_s: int = 20
    database_path: Path = WLAN_DATABASE_PATH


WLAN_CONFIG = WlanConfig()
