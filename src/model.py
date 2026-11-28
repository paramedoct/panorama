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
