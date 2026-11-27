from __future__ import annotations

import errno
import socket
import struct
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

from collection.ble_scanner import (
    BleScanner,
    _bind_user_channel,
    open_ble_scanner,
    parse_advertising_reports,
)
from model import BleLocalName, BleScan, ScanError, ble_local_name
from storage.ble_database import open_ble_database, save_ble_scan
from storage.ble_history import list_ble_devices


def _packet(event: int, data: bytes) -> bytes:
    return bytes((4, event, len(data))) + data


def _complete(opcode: int, status: int = 0) -> bytes:
    return _packet(0x0E, struct.pack("<BHB", 1, opcode, status))


def _report(kind: int, address_type: int, data: bytes, rssi: int) -> bytes:
    return (
        bytes((kind, address_type))
        + bytes.fromhex("665544332211")
        + bytes((len(data),))
        + data
        + struct.pack("<b", rssi)
    )


class BleScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sock = MagicMock(spec=socket.socket)
        self.sock.send.side_effect = len
        self.stop = Event()
        self.scanner = BleScanner(self.sock)

    def test_user_channel_binding_uses_linux_sockaddr(self) -> None:
        self.sock.fileno.return_value = 42
        with patch("collection.ble_scanner.ctypes.CDLL") as libc:
            bind = libc.return_value.bind
            bind.return_value = 0
            _bind_user_channel(self.sock, 0)
            bind.assert_called_once_with(
                42, struct.pack("=HHH", socket.AF_BLUETOOTH, 0, 1), 6
            )

    def test_reports_have_reversed_addresses_and_signed_or_missing_rssi(self) -> None:
        received_at = datetime.now(UTC)
        payload = b"\x02\x02" + _report(0, 0, b"abc", -87) + _report(4, 1, b"", 127)
        public, random = parse_advertising_reports(payload, received_at)
        self.assertEqual(public.address, "11:22:33:44:55:66")
        self.assertEqual((public.address_type, random.address_type), (0, 1))
        self.assertEqual((public.advertising_type, random.advertising_type), (0, 4))
        self.assertEqual(public.received_at, received_at)
        self.assertEqual(public.rssi_dbm, -87)
        self.assertIsNone(random.rssi_dbm)
        self.assertEqual(public.advertising_data, b"abc")
        self.assertEqual(random.advertising_data, b"")
        for malformed in (b"\x02", b"\x02\x00", payload[:-1], payload + b"\x00"):
            with self.subTest(malformed=malformed), self.assertRaises(ScanError):
                parse_advertising_reports(malformed, received_at)

    def test_active_scan_spans_windows_and_retains_name_from_scan_response(
        self,
    ) -> None:
        self.sock.__enter__.return_value = self.sock
        self.sock.recv.side_effect = [
            _complete(0x0C03),
            _complete(0x0C01),
            _complete(0x2001),
            _complete(0x200B),
            _complete(0x200C),
            _packet(
                0x3E,
                b"\x02\x02"
                + _report(0, 0, b"\x02\x08\x00", -70)
                + _report(0, 1, b"", -50),
            ),
            _packet(0x3E, b"\x02\x01" + _report(4, 0, b"\x04\x08Tag", -66)),
            _packet(0x3E, b"\x02\x01" + _report(0, 0, b"\x02\x01\x06", -65)),
            _packet(0x3E, b"\x02\x01" + _report(0, 0, b"", -50)),
            _complete(0x200C),
        ]
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch("collection.ble_scanner._bind_user_channel"),
            patch("collection.ble_scanner.time.monotonic", return_value=0.0),
            open_ble_scanner(self.stop) as scanner,
        ):
            with patch(
                "collection.ble_scanner.time.monotonic",
                side_effect=[0, 0, 30, 45, 60, 60, 75, 120],
            ):
                public, random = scanner.collect(60, self.stop)
                (next_public,) = scanner.collect(60, self.stop)
            self.assertEqual(self.sock.send.call_count, 5)
            self.sock.send.assert_called_with(b"\x01\x0c\x20\x02\x01\x00")
        self.assertEqual(
            (public.advertising_data, public.rssi_dbm), (b"\x02\x01\x06", -65)
        )
        self.assertEqual(next_public.rssi_dbm, -50)
        self.assertEqual(public.local_name, BleLocalName("Tag", complete=False))
        self.assertIsNone(random.local_name)
        self.assertEqual((random.address_type, random.rssi_dbm), (1, -50))
        commands = [call.args[0] for call in self.sock.send.call_args_list]
        self.assertEqual(commands[3], bytes.fromhex("010b200701500050000000"))
        self.assertEqual(
            commands[4:], [b"\x01\x0c\x20\x02\x01\x00", b"\x01\x0c\x20\x02\x00\x00"]
        )
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ble.sqlite3"
            timestamp = public.received_at.isoformat()
            with open_ble_database(database) as connection:
                save_ble_scan(
                    connection,
                    BleScan(timestamp, timestamp, "success", None, (public, random)),
                )
            self.assertEqual(
                {
                    device.address_type: device.name
                    for device in list_ble_devices(database)
                },
                {0: "Tag", 1: ""},
            )

    def test_local_name_handles_utf8_padding_and_invalid_names(self) -> None:
        utf8_name = "\u2605 Tag".encode()
        padded = bytes((len(utf8_name) + 3, 0x09)) + utf8_name + b"\x00\x00"
        self.assertEqual(
            ble_local_name(padded), BleLocalName("\u2605 Tag", complete=True)
        )
        for bad in (
            b"\x02\x09\x00",
            b"\x02\x09\xc3",
            b"\x04\x09\xef\xbf\xbd",
            b"\x02\x09\t",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(ble_local_name(bad))
                self.assertEqual(
                    ble_local_name(bad + b"\x04\x08Tag"),
                    BleLocalName("Tag", complete=False),
                )

    def test_command_timeout_and_rejection(self) -> None:
        for status in ("timeout", "failed"):
            self.sock.recv.side_effect = [TimeoutError(), _complete(0x0C03, 0x0C)]
            times = [0, 1, 2] if status == "timeout" else [0, 0, 0]
            with (
                self.subTest(status=status),
                patch("collection.ble_scanner.time.monotonic", side_effect=times),
                self.assertRaises(ScanError) as raised,
            ):
                self.scanner.prepare(self.stop)
            self.assertEqual(raised.exception.status, status)

    def test_interrupted_scan_disables_and_releases_controller(self) -> None:
        self.sock.__enter__.return_value = self.sock
        replies = iter(
            [
                _complete(0x0C03),
                _complete(0x0C01),
                _complete(0x2001),
                _complete(0x200B),
                _complete(0x200C),
                _packet(0x3E, b"\x02\x01" + _report(0, 0, b"", -55)),
                _complete(0x200C),
            ]
        )

        def receive(size: int) -> bytes:
            reply = next(replies)
            if reply[1] == 0x3E:
                self.stop.set()
            return reply

        self.sock.recv.side_effect = receive
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch("collection.ble_scanner._bind_user_channel"),
            self.assertRaises(ScanError) as raised,
            open_ble_scanner(self.stop) as scanner,
        ):
            scanner.collect(60, self.stop)
        self.assertEqual(raised.exception.status, "cancelled")
        self.sock.send.assert_called_with(b"\x01\x0c\x20\x02\x00\x00")
        self.sock.__exit__.assert_called_once()

    def test_busy_adapter_reports_owner_and_closes_socket(self) -> None:
        self.sock.__enter__.return_value = self.sock
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch(
                "collection.ble_scanner._bind_user_channel",
                side_effect=OSError(errno.EBUSY, "busy"),
            ),
            self.assertRaisesRegex(ScanError, "hci0 is in use by BlueZ"),
            open_ble_scanner(self.stop),
        ):
            self.fail("busy adapter was opened")
        self.sock.__exit__.assert_called_once()
