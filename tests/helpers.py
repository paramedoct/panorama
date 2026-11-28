from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event

from model import Boot
from radio.wlan.model import Observation, Scan
from storage.sqlite import connect_readonly

TEST_BOOT = Boot("test-boot", 1)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0

    def monotonic_ms(self) -> int:
        return self.now

    def wait(self, stop: Event, seconds: float) -> None:
        self.now += round(seconds * 1e3)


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
