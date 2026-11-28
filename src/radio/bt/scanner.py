from __future__ import annotations

import ctypes
import errno
import socket
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from threading import Event

from model import ScanError
from radio.bt.adapter import discover_bluetooth
from radio.bt.model import (
    BleReport,
    BluetoothReports,
    BtLocalName,
    ClassicReport,
    bluetooth_name,
    bt_local_name,
)

_HCI_CHANNEL_MONITOR = 2
_HCI_DEV_NONE = 0xFFFF
_MONITOR_HEADER = struct.Struct("<HHH")
_MONITOR_DELETE_INDEX = 0x01
_MONITOR_EVENT = 0x03
_MONITOR_CLOSE_INDEX = 0x09
_MAX_MONITOR_EVENT = _MONITOR_HEADER.size + 257
_INQUIRY_RESULT = 0x02
_REMOTE_NAME_COMPLETE = 0x07
_HARDWARE_ERROR = 0x10
_INQUIRY_WITH_RSSI = 0x22
_EXTENDED_INQUIRY_RESULT = 0x2F
_LE_META_EVENT = 0x3E
_LE_ADVERTISING_REPORT = 0x02
_LE_EXTENDED_ADVERTISING_REPORT = 0x0D
_LEGACY_EVENT_TYPES = {0x13: 0, 0x15: 1, 0x12: 2, 0x10: 3, 0x1B: 4, 0x1A: 4}
_STOP_POLL_S = 0.2


def _event(packet: bytes) -> tuple[int, bytes] | None:
    if not packet:
        raise ScanError("HCI monitor channel closed")
    if len(packet) < _MONITOR_HEADER.size:
        raise ScanError("truncated HCI monitor header")
    opcode, index, length = _MONITOR_HEADER.unpack_from(packet)
    if index != 0:
        return None
    if opcode in (_MONITOR_DELETE_INDEX, _MONITOR_CLOSE_INDEX):
        raise ScanError("hci0 became unavailable during Bluetooth discovery")
    if opcode != _MONITOR_EVENT:
        return None
    event = packet[_MONITOR_HEADER.size :]
    if len(event) != length or len(event) < 2 or len(event) != event[1] + 2:
        raise ScanError("malformed HCI event")
    if event[0] == _HARDWARE_ERROR:
        raise ScanError(f"HCI hardware error: {event[2:].hex()}")
    return event[0], event[2:]


def _address(raw: bytes) -> str:
    return raw[::-1].hex(":").upper()


def _rssi(raw: bytes) -> int | None:
    value = int.from_bytes(raw, signed=True)
    return None if value == 127 else value


def parse_advertising_reports(
    payload: bytes, received_elapsed_s: int
) -> tuple[BleReport, ...]:
    if payload.startswith(bytes([_LE_EXTENDED_ADVERTISING_REPORT])):
        return _legacy_reports_from_extended(payload, received_elapsed_s)
    if not payload.startswith(bytes([_LE_ADVERTISING_REPORT])):
        return ()
    if len(payload) < 2 or not 1 <= payload[1] <= 25:
        raise ScanError("invalid LE Advertising Report count")
    offset = 2
    reports: list[BleReport] = []
    for _ in range(payload[1]):
        if len(payload) < offset + 10:
            raise ScanError("truncated LE Advertising Report")
        data_end = offset + 9 + payload[offset + 8]
        if len(payload) <= data_end:
            raise ScanError("truncated LE Advertising Report data")
        advertising_data = payload[offset + 9 : data_end]
        reports.append(
            BleReport(
                address_type=payload[offset + 1],
                address=_address(payload[offset + 2 : offset + 8]),
                received_elapsed_s=received_elapsed_s,
                advertising_type=payload[offset],
                rssi_dbm=_rssi(payload[data_end : data_end + 1]),
                advertising_data=advertising_data,
                local_name=bt_local_name(advertising_data),
            )
        )
        offset = data_end + 1
    if offset != len(payload):
        raise ScanError("unexpected trailing LE Advertising Report data")
    return tuple(reports)


def _legacy_reports_from_extended(
    payload: bytes, received_elapsed_s: int
) -> tuple[BleReport, ...]:
    # A newer controller can deliver legacy PDUs in Extended Advertising Reports.
    if len(payload) < 2:
        raise ScanError("truncated LE Extended Advertising Report")
    offset = 2
    reports: list[BleReport] = []
    for _ in range(payload[1]):
        if len(payload) < offset + 24:
            raise ScanError("truncated LE Extended Advertising Report")
        end = offset + 24 + payload[offset + 23]
        if len(payload) < end:
            raise ScanError("truncated LE Extended Advertising Report data")
        kind = _LEGACY_EVENT_TYPES.get(
            int.from_bytes(payload[offset : offset + 2], "little")
        )
        if kind is not None:
            data = payload[offset + 24 : end]
            reports.append(
                BleReport(
                    payload[offset + 2],
                    _address(payload[offset + 3 : offset + 9]),
                    received_elapsed_s,
                    kind,
                    _rssi(payload[offset + 13 : offset + 14]),
                    data,
                    bt_local_name(data),
                )
            )
        offset = end
    if offset != len(payload):
        raise ScanError("unexpected trailing LE Extended Advertising Report data")
    return tuple(reports)


def _inquiry_reports(
    kind: int, payload: bytes, received_elapsed_s: int
) -> tuple[ClassicReport, ...]:
    if not payload or not payload[0]:
        raise ScanError("invalid Classic inquiry response count")
    count = payload[0]
    if kind == _EXTENDED_INQUIRY_RESULT:
        if count != 1 or len(payload) != 255:
            raise ScanError("malformed Classic extended inquiry response")
        return (
            ClassicReport(
                _address(payload[1:7]),
                received_elapsed_s,
                _rssi(payload[14:15]),
                payload[15:],
            ),
        )
    size, remainder = divmod(len(payload) - 1, count)
    sizes = (14, 15) if kind == _INQUIRY_WITH_RSSI else (14,)
    if remainder or size not in sizes:
        raise ScanError("malformed Classic inquiry response")
    return tuple(
        ClassicReport(
            _address(payload[offset : offset + 6]),
            received_elapsed_s,
            _rssi(payload[offset + size - 1 : offset + size])
            if kind == _INQUIRY_WITH_RSSI
            else None,
            b"",
        )
        for offset in range(1, len(payload), size)
    )


def _bind_monitor_channel(sock: socket.socket) -> None:
    # Python 3.13 does not expose the third sockaddr_hci field on all builds.
    address = struct.pack(
        "=HHH", socket.AF_BLUETOOTH, _HCI_DEV_NONE, _HCI_CHANNEL_MONITOR
    )
    bind = ctypes.CDLL(None, use_errno=True).bind
    bind.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    bind.restype = ctypes.c_int
    if bind(sock.fileno(), address, len(address)) == -1:
        code = ctypes.get_errno()
        raise OSError(code, f"cannot bind HCI monitor channel: {errno.errorcode[code]}")


def _check_stop(stop: Event | None) -> None:
    if stop is not None and stop.is_set():
        raise ScanError("Bluetooth scan interrupted", "cancelled")


class BtScanner:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock

    def _receive(self, timeout: float) -> bytes | None:
        self.sock.settimeout(min(timeout, _STOP_POLL_S))
        try:
            return self.sock.recv(_MAX_MONITOR_EVENT)
        except TimeoutError:
            return None

    def collect(self, duration_s: float, stop: Event) -> BluetoothReports:
        latest: dict[tuple[int, str], BleReport] = {}
        classic: dict[str, ClassicReport] = {}
        classic_names: dict[str, BtLocalName] = {}
        deadline = time.monotonic() + duration_s
        while True:
            _check_stop(stop)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return BluetoothReports(
                    tuple(latest.values()),
                    tuple(classic.values()),
                    tuple(classic_names.items()),
                )
            packet = self._receive(remaining)
            if packet is None:
                continue
            received_elapsed_s = time.monotonic_ns() // 1_000_000_000
            event = _event(packet)
            if event is None:
                continue
            kind, payload = event
            if kind == _LE_META_EVENT:
                for report in parse_advertising_reports(payload, received_elapsed_s):
                    identity = (report.address_type, report.address)
                    previous = latest.get(identity)
                    previous_name = previous.local_name if previous else None
                    name = report.local_name
                    if previous_name is not None and (
                        name is None or previous_name.complete > name.complete
                    ):
                        report = replace(report, local_name=previous_name)
                    latest[identity] = report
            elif kind in (
                _INQUIRY_RESULT,
                _INQUIRY_WITH_RSSI,
                _EXTENDED_INQUIRY_RESULT,
            ):
                for item in _inquiry_reports(kind, payload, received_elapsed_s):
                    name = bt_local_name(item.inquiry_data)
                    previous_name = classic_names.get(item.address)
                    if name is not None and (
                        previous_name is None or name.complete >= previous_name.complete
                    ):
                        classic_names[item.address] = name
                    classic[item.address] = item
            elif (
                kind == _REMOTE_NAME_COMPLETE
                and len(payload) == 255
                and payload[0] == 0
            ):
                name_text = bluetooth_name(payload[7:].split(b"\0", 1)[0])
                if name_text:
                    classic_names[_address(payload[1:7])] = BtLocalName(name_text, True)


@contextmanager
def open_bt_scanner(stop: Event) -> Iterator[BtScanner]:
    _check_stop(stop)
    with socket.socket(
        socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI
    ) as sock:
        _bind_monitor_channel(sock)
        with discover_bluetooth():
            yield BtScanner(sock)
