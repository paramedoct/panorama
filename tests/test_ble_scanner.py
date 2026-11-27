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
    _bind_monitor_channel,
    _inquiry_reports,
    open_ble_scanner,
    parse_advertising_reports,
)
from model import BleLocalName, BleScan, ScanError, ble_local_name
from storage.ble_database import open_ble_database, save_ble_scan
from storage.ble_history import list_bluetooth_devices

_ADDRESS = bytes.fromhex("665544332211")


def _packet(event: int, data: bytes, *, index: int = 0) -> bytes:
    return struct.pack("<HHHBB", 3, index, len(data) + 2, event, len(data)) + data


def _report(kind: int, address_type: int, data: bytes, rssi: int) -> bytes:
    return (
        bytes((kind, address_type))
        + _ADDRESS
        + bytes((len(data),))
        + data
        + struct.pack("<b", rssi)
    )


class BleScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sock = MagicMock(spec=socket.socket)
        self.stop = Event()
        self.scanner = BleScanner(self.sock)

    def test_monitor_channel_binding_uses_linux_sockaddr(self) -> None:
        self.sock.fileno.return_value = 42
        with patch("collection.ble_scanner.ctypes.CDLL") as libc:
            bind = libc.return_value.bind
            bind.return_value = 0
            _bind_monitor_channel(self.sock)
            bind.assert_called_once_with(
                42, struct.pack("=HHH", socket.AF_BLUETOOTH, 0xFFFF, 2), 6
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

    def test_mixed_discovery_spans_windows_and_retains_names(
        self,
    ) -> None:
        self.sock.__enter__.return_value = self.sock
        self.sock.recv.side_effect = [
            _packet(
                0x2F,
                b"\x01"
                + _ADDRESS
                + bytes(7)
                + b"\xb0"
                + b"\x04\x08Box".ljust(240, b"\0"),
            ),
            _packet(0x22, b"\x01" + _ADDRESS + bytes(7) + b"\xb1", index=1),
            _packet(
                0x3E,
                b"\x02\x02"
                + _report(0, 0, b"\x02\x08\x00", -70)
                + _report(0, 1, b"", -50),
            ),
            _packet(0x3E, b"\x02\x01" + _report(4, 0, b"\x04\x08Tag", -66)),
            _packet(0x3E, b"\x02\x01" + _report(0, 0, b"\x02\x01\x06", -65)),
            _packet(0x3E, b"\x02\x01" + _report(0, 0, b"", -50)),
            _packet(0x07, b"\x00" + _ADDRESS + b"Classic Box".ljust(248, b"\0")),
        ]
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch("collection.ble_scanner._bind_monitor_channel"),
            patch("collection.ble_scanner.discover_bluetooth") as discover,
            patch(
                "collection.ble_scanner.time.monotonic",
                side_effect=[0, 0, 1, 2, 30, 45, 60, 60, 75, 76, 120],
            ),
            open_ble_scanner(self.stop) as scanner,
        ):
            first = scanner.collect(60, self.stop)
            second = scanner.collect(60, self.stop)
        discover.assert_called_once_with()
        discover.return_value.__exit__.assert_called_once()
        self.sock.send.assert_not_called()
        public, random = first.ble
        (next_public,) = second.ble
        (classic,) = first.classic
        self.assertEqual((classic.address, classic.rssi_dbm), (public.address, -80))
        self.assertTrue(classic.inquiry_data.startswith(b"\x04\x08Box"))
        self.assertEqual(
            first.classic_names,
            ((classic.address, BleLocalName("Box", complete=False)),),
        )
        self.assertEqual(second.classic, ())
        self.assertEqual(
            second.classic_names,
            ((classic.address, BleLocalName("Classic Box", complete=True)),),
        )
        self.assertEqual(
            (public.advertising_data, public.rssi_dbm), (b"\x02\x01\x06", -65)
        )
        self.assertEqual(next_public.rssi_dbm, -50)
        self.assertEqual(public.local_name, BleLocalName("Tag", complete=False))
        self.assertIsNone(random.local_name)
        self.assertEqual((random.address_type, random.rssi_dbm), (1, -50))
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ble.sqlite3"
            timestamp = public.received_at.isoformat()
            with open_ble_database(database) as connection:
                for batch in (first, second):
                    save_ble_scan(
                        connection,
                        BleScan(
                            timestamp,
                            timestamp,
                            "success",
                            None,
                            batch.ble,
                            batch.classic,
                            batch.classic_names,
                        ),
                    )
            self.assertEqual(
                {
                    device.address_type: device.name
                    for device in list_bluetooth_devices(database)
                },
                {0: "Tag", 1: "", None: "Classic Box"},
            )

    def test_legacy_scan_response_in_extended_report(self) -> None:
        prefix = b"\x1b\x00\x01" + _ADDRESS + bytes(4) + b"\xd4" + bytes(9)
        data = b"\x04\x09Tag"
        reports = parse_advertising_reports(
            b"\x0d\x01" + prefix + bytes([len(data)]) + data, datetime.now(UTC)
        )
        (report,) = reports
        self.assertEqual((report.address_type, report.advertising_type), (1, 4))
        self.assertEqual((report.rssi_dbm, report.advertising_data), (-44, data))
        self.assertEqual(report.local_name, BleLocalName("Tag", complete=True))

    def test_inquiry_with_and_without_rssi(self) -> None:
        received_at = datetime.now(UTC)
        for event, fields, expected in (
            (0x02, bytes(8), None),
            (0x22, bytes(7) + b"\xc4", -60),
            (0x22, bytes(8) + b"\xc4", -60),
        ):
            with self.subTest(event=event, fields=fields):
                payload = b"\x02" + _ADDRESS + fields + bytes(6) + fields
                first, second = _inquiry_reports(event, payload, received_at)
                self.assertEqual(first.address, "11:22:33:44:55:66")
                self.assertEqual(second.address, "00:00:00:00:00:00")
                self.assertEqual(
                    (first.rssi_dbm, second.rssi_dbm), (expected, expected)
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

    def test_monitor_reports_controller_loss(self) -> None:
        for packet in (struct.pack("<HHH", 9, 0, 0), _packet(0x10, b"\x01")):
            self.sock.recv.return_value = packet
            with (
                self.subTest(packet=packet),
                self.assertRaises(ScanError) as raised,
            ):
                self.scanner.collect(60, self.stop)
            self.assertEqual(raised.exception.status, "failed")

    def test_interrupted_scan_closes_discovery_and_monitor(self) -> None:
        self.sock.__enter__.return_value = self.sock

        def receive(size: int) -> bytes:
            self.stop.set()
            return _packet(0x3E, b"\x02\x01" + _report(0, 0, b"", -55))

        self.sock.recv.side_effect = receive
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch("collection.ble_scanner._bind_monitor_channel"),
            patch("collection.ble_scanner.discover_bluetooth") as discover,
            self.assertRaises(ScanError) as raised,
            open_ble_scanner(self.stop) as scanner,
        ):
            scanner.collect(60, self.stop)
        self.assertEqual(raised.exception.status, "cancelled")
        discover.return_value.__exit__.assert_called_once()
        self.sock.__exit__.assert_called_once()

    def test_monitor_binding_failure_closes_socket(self) -> None:
        self.sock.__enter__.return_value = self.sock
        with (
            patch("collection.ble_scanner.socket.socket", return_value=self.sock),
            patch(
                "collection.ble_scanner._bind_monitor_channel",
                side_effect=OSError(errno.EPERM, "Operation not permitted"),
            ),
            self.assertRaises(PermissionError),
            open_ble_scanner(self.stop),
        ):
            self.fail("monitor was opened")
        self.sock.__exit__.assert_called_once()
