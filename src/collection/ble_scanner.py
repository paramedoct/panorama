from __future__ import annotations

import ctypes
import errno
import logging
import socket
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event

from model import BleReport, ScanError, ble_local_name

_LOG = logging.getLogger(__name__)
_HCI_CHANNEL_USER = 1
_COMMAND_PACKET = 0x01
_EVENT_PACKET = 0x04
_COMMAND_COMPLETE = 0x0E
_COMMAND_STATUS = 0x0F
_HARDWARE_ERROR = 0x10
_LE_META_EVENT = 0x3E
_LE_ADVERTISING_REPORT = 0x02
_RESET = 0x0C03
_SET_EVENT_MASK = 0x0C01
_LE_SET_EVENT_MASK = 0x2001
_LE_SET_SCAN_PARAMETERS = 0x200B
_LE_SET_SCAN_ENABLE = 0x200C
_LE_SCAN_ACTIVE = 0x01
_COMMAND_TIMEOUT_S = 2.0
_STOP_POLL_S = 0.2


def _event(packet: bytes) -> tuple[int, bytes] | None:
    if not packet:
        raise ScanError("HCI user channel closed")
    if packet[0] != _EVENT_PACKET:
        return None
    if len(packet) < 3 or len(packet) != packet[2] + 3:
        raise ScanError("malformed HCI event")
    if packet[1] == _HARDWARE_ERROR:
        raise ScanError(f"HCI hardware error: {packet[3:].hex()}")
    return packet[1], packet[3:]


def parse_advertising_reports(
    payload: bytes, received_at: datetime
) -> tuple[BleReport, ...]:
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
        rssi = int.from_bytes(payload[data_end : data_end + 1], signed=True)
        advertising_data = payload[offset + 9 : data_end]
        reports.append(
            BleReport(
                address_type=payload[offset + 1],
                address=payload[offset + 2 : offset + 8][::-1].hex(":").upper(),
                received_at=received_at,
                advertising_type=payload[offset],
                rssi_dbm=None if rssi == 127 else rssi,
                advertising_data=advertising_data,
                local_name=ble_local_name(advertising_data),
            )
        )
        offset = data_end + 1
    if offset != len(payload):
        raise ScanError("unexpected trailing LE Advertising Report data")
    return tuple(reports)


def _bind_user_channel(sock: socket.socket, index: int) -> None:
    # Python 3.13 does not expose the third sockaddr_hci field on all builds.
    address = struct.pack("=HHH", socket.AF_BLUETOOTH, index, _HCI_CHANNEL_USER)
    bind = ctypes.CDLL(None, use_errno=True).bind
    bind.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    bind.restype = ctypes.c_int
    if bind(sock.fileno(), address, len(address)) == -1:
        code = ctypes.get_errno()
        raise OSError(
            code, f"cannot bind hci{index} user channel: {errno.errorcode[code]}"
        )


def _check_stop(stop: Event | None) -> None:
    if stop is not None and stop.is_set():
        raise ScanError("BLE scan interrupted", "cancelled")


class BleScanner:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock

    def _receive(self, timeout: float) -> bytes | None:
        self.sock.settimeout(min(timeout, _STOP_POLL_S))
        try:
            return self.sock.recv(258)
        except TimeoutError:
            return None

    def _command(
        self, opcode: int, parameters: bytes = b"", stop: Event | None = None
    ) -> None:
        _check_stop(stop)
        deadline = time.monotonic() + _COMMAND_TIMEOUT_S
        packet = struct.pack("<BHB", _COMMAND_PACKET, opcode, len(parameters))
        try:
            self.sock.settimeout(_COMMAND_TIMEOUT_S)
            if self.sock.send(packet + parameters) != len(packet) + len(parameters):
                raise ScanError(f"incomplete HCI command 0x{opcode:04x}")
            while True:
                _check_stop(stop)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                reply = self._receive(remaining)
                event = _event(reply) if reply is not None else None
                if event is None:
                    continue
                kind, data = event
                if kind == _COMMAND_COMPLETE and len(data) >= 4:
                    reply_opcode, status = struct.unpack_from("<HB", data, 1)
                    if reply_opcode == opcode and status == 0:
                        return
                elif kind == _COMMAND_STATUS and len(data) >= 4:
                    status, _, reply_opcode = struct.unpack_from("<BBH", data)
                else:
                    continue
                if reply_opcode == opcode and status != 0:
                    raise ScanError(
                        f"HCI command 0x{opcode:04x} failed: 0x{status:02x}"
                    )
        except TimeoutError as error:
            raise ScanError(
                f"HCI command 0x{opcode:04x} timed out", "timeout"
            ) from error
        except OSError as error:
            raise ScanError(f"HCI command 0x{opcode:04x}: {error}") from error

    def prepare(self, stop: Event) -> None:
        self._command(_RESET, stop=stop)
        # Enable Hardware Error and LE Meta events, and the LE Advertising subevent.
        self._command(_SET_EVENT_MASK, struct.pack("<Q", (1 << 15) | (1 << 61)), stop)
        self._command(_LE_SET_EVENT_MASK, struct.pack("<Q", 1 << 1), stop)
        # Active, 50 ms interval and window, public address, accept all.
        self._command(
            _LE_SET_SCAN_PARAMETERS,
            struct.pack("<BHHBB", _LE_SCAN_ACTIVE, 80, 80, 0, 0),
            stop,
        )

    def scan(self, duration_s: float, stop: Event) -> tuple[BleReport, ...]:
        latest: dict[tuple[int, str], BleReport] = {}
        _check_stop(stop)
        try:
            # Keep controller duplicate filtering off to retain the last report.
            self._command(_LE_SET_SCAN_ENABLE, b"\x01\x00", stop)
            deadline = time.monotonic() + duration_s
            while True:
                _check_stop(stop)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                packet = self._receive(remaining)
                if packet is None:
                    continue
                received_at = datetime.now(UTC)
                event = _event(packet)
                if event is not None and event[0] == _LE_META_EVENT:
                    for report in parse_advertising_reports(event[1], received_at):
                        identity = (report.address_type, report.address)
                        previous = latest.get(identity)
                        previous_name = previous.local_name if previous else None
                        name = report.local_name
                        if previous_name is not None and (
                            name is None or previous_name.complete > name.complete
                        ):
                            report = replace(report, local_name=previous_name)
                        latest[identity] = report
        except BaseException:
            try:
                self._command(_LE_SET_SCAN_ENABLE, b"\x00\x00")
            except ScanError as error:
                _LOG.warning("could not disable BLE scanning: %s", error)
            raise
        self._command(_LE_SET_SCAN_ENABLE, b"\x00\x00")
        return tuple(latest.values())


@contextmanager
def open_ble_scanner(stop: Event) -> Iterator[BleScanner]:
    _check_stop(stop)
    with socket.socket(
        socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI
    ) as sock:
        try:
            _bind_user_channel(sock, 0)
        except OSError as error:
            if error.errno in (errno.EBUSY, errno.EUSERS):
                raise ScanError("hci0 is in use by BlueZ or another process") from error
            raise
        scanner = BleScanner(sock)
        scanner.prepare(stop)
        yield scanner
