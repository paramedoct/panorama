from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ScanStatus = Literal["success", "failed", "timeout", "cancelled"]


@dataclass(frozen=True)
class Boot:
    boot_id: str
    boot_number: int


def format_elapsed(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class ScanError(RuntimeError):
    def __init__(self, message: str, status: ScanStatus = "failed") -> None:
        super().__init__(message)
        self.status = status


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


@dataclass(frozen=True)
class BtLocalName:
    text: str
    complete: bool


def bluetooth_name(raw: bytes) -> str:
    try:
        name = raw.rstrip(b"\0").decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return name if name.strip() and name.isprintable() and "\ufffd" not in name else ""


def bt_local_name(data: bytes) -> BtLocalName | None:
    shortened = None
    offset = 0
    while offset < len(data):
        length = data[offset]
        end = offset + 1 + length
        if length == 0 or end > len(data):
            break
        kind = data[offset + 1]
        raw = data[offset + 2 : end]
        offset = end
        if kind not in (0x08, 0x09):
            continue
        name = bluetooth_name(raw)
        if not name:
            continue
        if kind == 0x09:
            return BtLocalName(name, complete=True)
        shortened = BtLocalName(name, complete=False)
    return shortened


@dataclass(frozen=True)
class BleReport:
    address_type: int
    address: str
    received_elapsed_s: int
    advertising_type: int
    rssi_dbm: int | None
    advertising_data: bytes
    local_name: BtLocalName | None = None


@dataclass(frozen=True)
class ClassicReport:
    address: str
    received_elapsed_s: int
    rssi_dbm: int | None
    inquiry_data: bytes


@dataclass(frozen=True)
class BluetoothReports:
    ble: tuple[BleReport, ...] = ()
    classic: tuple[ClassicReport, ...] = ()
    classic_names: tuple[tuple[str, BtLocalName], ...] = ()


@dataclass(frozen=True)
class BtScan:
    started_elapsed_s: int
    finished_elapsed_s: int
    boot: Boot
    status: ScanStatus
    error: str | None
    reports: tuple[BleReport, ...]
    classic_reports: tuple[ClassicReport, ...] = ()
    classic_names: tuple[tuple[str, BtLocalName], ...] = ()
