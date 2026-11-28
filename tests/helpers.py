from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from model import Boot, Observation, Scan
from storage.database import connect_readonly

TEST_BOOT = Boot("test-boot", 1)


def sample_scan(*observations: Observation) -> Scan:
    return Scan(
        "wlan0",
        0,
        1,
        TEST_BOOT,
        "success",
        observations=observations,
    )


def executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


def observation_history(path: Path) -> list[dict[str, object]]:
    with closing(connect_readonly(path)) as reader:
        reader.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in reader.execute(
                "SELECT s.*, o.bssid, o.frequency_mhz, o.ssid_bytes, "
                "o.ssid_display, o.signal_dbm, o.channel, o.security_json, "
                "o.wifi_generations_json, o.wifi_generation "
                "FROM scan AS s LEFT JOIN observation AS o ON o.scan_id = s.id "
                "ORDER BY s.id DESC, o.bssid, o.frequency_mhz"
            )
        ]
