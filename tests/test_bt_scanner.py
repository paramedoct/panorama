from __future__ import annotations

import errno
import socket
import struct
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

from collection.bt_scanner import (
    BtScanner,
    _bind_monitor_channel,
    _inquiry_reports,
    open_bt_scanner,
    parse_advertising_reports,
)
from model import BtLocalName, BtScan, ScanError, bt_local_name
from storage.bt_database import open_bt_database, save_bt_scan
from storage.history import ObservationCount, list_observation_counts
from tests.helpers import TEST_BOOT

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


class BtScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sock = MagicMock(spec=socket.socket)
        self.stop = Event()
        self.scanner = BtScanner(self.sock)

    def test_monitor_channel_binding_uses_linux_sockaddr(self) -> None:
        self.sock.fileno.return_value = 42
        with patch("collection.bt_scanner.ctypes.CDLL") as libc:
            bind = libc.return_value.bind
            bind.return_value = 0
            _bind_monitor_channel(self.sock)
            bind.assert_called_once_with(
                42, struct.pack("=HHH", socket.AF_BLUETOOTH, 0xFFFF, 2), 6
            )

    def test_reports_have_reversed_addresses_and_signed_or_missing_rssi(self) -> None:
        received_elapsed_s = 42
        payload = b"\x02\x02" + _report(0, 0, b"abc", -87) + _report(4, 1, b"", 127)
        public, random = parse_advertising_reports(payload, received_elapsed_s)
        self.assertEqual(public.address, "11:22:33:44:55:66")
        self.assertEqual((public.address_type, random.address_type), (0, 1))
        self.assertEqual((public.advertising_type, random.advertising_type), (0, 4))
        self.assertEqual(public.received_elapsed_s, received_elapsed_s)
        self.assertEqual(public.rssi_dbm, -87)
        self.assertIsNone(random.rssi_dbm)
        self.assertEqual(public.advertising_data, b"abc")
        self.assertEqual(random.advertising_data, b"")
        for malformed in (b"\x02", b"\x02\x00", payload[:-1], payload + b"\x00"):
            with self.subTest(malformed=malformed), self.assertRaises(ScanError):
                parse_advertising_reports(malformed, received_elapsed_s)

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
            patch("collection.bt_scanner.socket.socket", return_value=self.sock),
            patch("collection.bt_scanner._bind_monitor_channel"),
            patch("collection.bt_scanner.discover_bluetooth") as discover,
            patch(
                "collection.bt_scanner.time.monotonic",
                side_effect=[0, 0, 1, 2, 30, 45, 60, 60, 75, 76, 120],
            ),
            patch(
                "collection.bt_scanner.time.monotonic_ns",
                side_effect=[
                    1_500_000_000,
                    2_000_000_000,
                    3_500_000_000,
                    31_500_000_000,
                    46_500_000_000,
                    75_000_000_001,
                    76_000_000_000,
                ],
            ),
            open_bt_scanner(self.stop) as scanner,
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
            ((classic.address, BtLocalName("Box", complete=False)),),
        )
        self.assertEqual(second.classic, ())
        self.assertEqual(
            second.classic_names,
            ((classic.address, BtLocalName("Classic Box", complete=True)),),
        )
        self.assertEqual(
            (public.advertising_data, public.rssi_dbm), (b"\x02\x01\x06", -65)
        )
        self.assertEqual(next_public.rssi_dbm, -50)
        self.assertEqual(classic.received_elapsed_s, 1)
        self.assertEqual(public.received_elapsed_s, 46)
        self.assertEqual(next_public.received_elapsed_s, 75)
        self.assertEqual(public.local_name, BtLocalName("Tag", complete=False))
        self.assertIsNone(random.local_name)
        self.assertEqual((random.address_type, random.rssi_dbm), (1, -50))
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "bt.sqlite3"
            with open_bt_database(database) as connection:
                for start, batch in ((0, first), (60, second)):
                    save_bt_scan(
                        connection,
                        BtScan(
                            start,
                            start + 60,
                            TEST_BOOT,
                            "success",
                            None,
                            batch.ble,
                            batch.classic,
                            batch.classic_names,
                        ),
                    )
            self.assertCountEqual(
                list_observation_counts(
                    database.with_name("wlan.sqlite3"), database, TEST_BOOT.boot_id
                ),
                [
                    ObservationCount(2, "ble", "Tag", -50, "public"),
                    ObservationCount(1, "ble", random.address, -50, "nrpa"),
                    ObservationCount(1, "classic", "Classic Box", -80),
                ],
            )

    def test_legacy_scan_response_in_extended_report(self) -> None:
        prefix = b"\x1b\x00\x01" + _ADDRESS + bytes(4) + b"\xd4" + bytes(9)
        data = b"\x04\x09Tag"
        reports = parse_advertising_reports(
            b"\x0d\x01" + prefix + bytes([len(data)]) + data, 42
        )
        (report,) = reports
        self.assertEqual((report.address_type, report.advertising_type), (1, 4))
        self.assertEqual((report.rssi_dbm, report.advertising_data), (-44, data))
        self.assertEqual(report.local_name, BtLocalName("Tag", complete=True))

    def test_inquiry_with_and_without_rssi(self) -> None:
        received_elapsed_s = 42
        for event, fields, expected in (
            (0x02, bytes(8), None),
            (0x22, bytes(7) + b"\xc4", -60),
            (0x22, bytes(8) + b"\xc4", -60),
        ):
            with self.subTest(event=event, fields=fields):
                payload = b"\x02" + _ADDRESS + fields + bytes(6) + fields
                first, second = _inquiry_reports(event, payload, received_elapsed_s)
                self.assertEqual(first.address, "11:22:33:44:55:66")
                self.assertEqual(second.address, "00:00:00:00:00:00")
                self.assertEqual(
                    (first.rssi_dbm, second.rssi_dbm), (expected, expected)
                )

    def test_local_name_handles_utf8_padding_and_invalid_names(self) -> None:
        utf8_name = "\u2605 Tag".encode()
        padded = bytes((len(utf8_name) + 3, 0x09)) + utf8_name + b"\x00\x00"
        self.assertEqual(
            bt_local_name(padded), BtLocalName("\u2605 Tag", complete=True)
        )
        for bad in (
            b"\x02\x09\x00",
            b"\x02\x09\xc3",
            b"\x04\x09\xef\xbf\xbd",
            b"\x02\x09\t",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(bt_local_name(bad))
                self.assertEqual(
                    bt_local_name(bad + b"\x04\x08Tag"),
                    BtLocalName("Tag", complete=False),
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
            patch("collection.bt_scanner.socket.socket", return_value=self.sock),
            patch("collection.bt_scanner._bind_monitor_channel"),
            patch("collection.bt_scanner.discover_bluetooth") as discover,
            self.assertRaises(ScanError) as raised,
            open_bt_scanner(self.stop) as scanner,
        ):
            scanner.collect(60, self.stop)
        self.assertEqual(raised.exception.status, "cancelled")
        discover.return_value.__exit__.assert_called_once()
        self.sock.__exit__.assert_called_once()

    def test_monitor_binding_failure_closes_socket(self) -> None:
        self.sock.__enter__.return_value = self.sock
        with (
            patch("collection.bt_scanner.socket.socket", return_value=self.sock),
            patch(
                "collection.bt_scanner._bind_monitor_channel",
                side_effect=OSError(errno.EPERM, "Operation not permitted"),
            ),
            self.assertRaises(PermissionError),
            open_bt_scanner(self.stop),
        ):
            self.fail("monitor was opened")
        self.sock.__exit__.assert_called_once()
