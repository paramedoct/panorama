from __future__ import annotations

from dataclasses import dataclass

from model import Boot, ScanStatus


@dataclass(frozen=True)
class Observation:
    bssid: str
    frequency_mhz: int
    ssid_bytes: bytes | None = None
    ssid_display: str | None = None
    signal_dbm: float | None = None
    channel: int | None = None
    security_json: str | None = None
    wifi_generations: tuple[int, ...] | None = None

    @property
    def wifi_generation(self) -> int | None:
        """Highest advertised generation; missing information remains unknown."""
        return max(self.wifi_generations) if self.wifi_generations else None


@dataclass(frozen=True)
class Scan:
    device: str
    started_elapsed_s: int
    finished_elapsed_s: int
    boot: Boot
    status: ScanStatus
    error: str | None = None
    observations: tuple[Observation, ...] = ()
