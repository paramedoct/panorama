from __future__ import annotations

import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from radio.bt.database import open_bt_database, save_bt_scan
from radio.bt.model import BtScan
from radio.wlan.database import Storage
from storage.backup import send_all_backup, send_backup
from storage.boots import register_boot
from tests.helpers import sample_scan


class BackupTests(unittest.TestCase):
    def test_live_backup_includes_wal_and_excludes_uncommitted_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history with spaces.db"
            sent: list[Path] = []
            with closing(sqlite3.connect(database)) as writer:
                writer.execute("PRAGMA journal_mode = WAL")
                writer.execute("PRAGMA wal_autocheckpoint = 0")
                writer.execute("CREATE TABLE history (id INTEGER)")
                writer.execute("INSERT INTO history VALUES (1)")
                writer.commit()
                writer.execute("INSERT INTO history VALUES (2)")
                self.assertTrue(Path(str(database) + "-wal").exists())

                def transfer(
                    arguments: list[str], *, check: bool
                ) -> subprocess.CompletedProcess[str]:
                    self.assertFalse(check)
                    self.assertEqual(arguments[0], "/usr/bin/sz")
                    snapshot = Path(arguments[1])
                    sent.append(snapshot)
                    self.assertEqual(snapshot.name, database.name)
                    self.assertNotEqual(snapshot, database)
                    with closing(sqlite3.connect(snapshot)) as reader:
                        self.assertEqual(
                            reader.execute("SELECT * FROM history").fetchall(), [(1,)]
                        )
                        self.assertEqual(
                            reader.execute("PRAGMA integrity_check").fetchone(), ("ok",)
                        )
                        self.assertEqual(
                            reader.execute("PRAGMA journal_mode").fetchone(),
                            ("delete",),
                        )
                    # The collector can keep committing while sz sends the snapshot.
                    writer.commit()
                    return subprocess.CompletedProcess(arguments, 0)

                with (
                    patch("storage.backup.shutil.which", return_value="/usr/bin/sz"),
                    patch("storage.backup.subprocess.run", side_effect=transfer),
                ):
                    self.assertEqual(send_backup(database), 0)
                self.assertEqual(
                    writer.execute("SELECT * FROM history").fetchall(), [(1,), (2,)]
                )
            self.assertEqual(len(sent), 1)
            self.assertFalse(sent[0].parent.exists())

    def test_transfer_failure_is_returned_and_snapshot_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history.db"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("CREATE TABLE history (id INTEGER)")
            with (
                patch("storage.backup.shutil.which", return_value="/usr/bin/sz"),
                patch(
                    "storage.backup.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 7),
                ) as run,
            ):
                self.assertEqual(send_backup(database), 7)
                snapshot = Path(run.call_args.args[0][1])
                self.assertFalse(snapshot.parent.exists())
                self.assertTrue(database.exists())

    def test_missing_database_is_not_created_or_sent(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("storage.backup.shutil.which", return_value="/usr/bin/sz"),
            patch("storage.backup.subprocess.run") as run,
        ):
            database = Path(directory) / "missing.db"
            with self.assertRaises(sqlite3.OperationalError):
                send_backup(database)
            self.assertFalse(database.exists())
            run.assert_not_called()

    def test_missing_sz_is_reported(self) -> None:
        with (
            patch("storage.backup.shutil.which", return_value=None),
            self.assertRaisesRegex(RuntimeError, "sz is required"),
        ):
            send_backup(Path("/missing.db"))

    def test_all_backup_sends_one_archive_of_existing_live_snapshots(self) -> None:
        for present in (
            ("wlan.sqlite3", "bt.sqlite3"),
            ("wlan.sqlite3",),
            ("bt.sqlite3",),
        ):
            with (
                self.subTest(present=present),
                tempfile.TemporaryDirectory() as directory,
                ExitStack() as resources,
            ):
                root = Path(directory)
                for index, name in enumerate(present):
                    writer = resources.enter_context(
                        closing(sqlite3.connect(root / name))
                    )
                    writer.execute("PRAGMA journal_mode = WAL")
                    writer.execute("PRAGMA wal_autocheckpoint = 0")
                    writer.execute("CREATE TABLE history (id INTEGER)")
                    writer.execute("INSERT INTO history VALUES (?)", (index,))
                    writer.commit()
                    writer.execute("INSERT INTO history VALUES (100)")
                sent: list[Path] = []

                def transfer(
                    arguments: list[str],
                    *,
                    check: bool,
                    sent: list[Path] = sent,
                    root: Path = root,
                    present: tuple[str, ...] = present,
                ) -> subprocess.CompletedProcess[str]:
                    self.assertFalse(check)
                    self.assertEqual(len(arguments), 2)
                    self.assertEqual(arguments[0], "/usr/bin/sz")
                    archive = Path(arguments[1])
                    self.assertEqual(archive.name, "panorama-backup.tar")
                    sent.append(archive)
                    restored = root / "restored"
                    with tarfile.open(archive) as package:
                        self.assertEqual(package.getnames(), list(present))
                        package.extractall(restored, filter="data")
                    for index, name in enumerate(present):
                        with closing(sqlite3.connect(restored / name)) as reader:
                            self.assertEqual(
                                reader.execute("SELECT * FROM history").fetchall(),
                                [(index,)],
                            )
                            self.assertEqual(
                                reader.execute("PRAGMA integrity_check").fetchone(),
                                ("ok",),
                            )
                            self.assertEqual(
                                reader.execute("PRAGMA journal_mode").fetchone(),
                                ("delete",),
                            )
                    return subprocess.CompletedProcess(arguments, 7)

                with (
                    patch("storage.backup.shutil.which", return_value="/usr/bin/sz"),
                    patch("storage.backup.subprocess.run", side_effect=transfer),
                ):
                    self.assertEqual(
                        send_all_backup(
                            root / "wlan.sqlite3",
                            root / "bt.sqlite3",
                            root / "boots.sqlite3",
                        ),
                        7,
                    )
                self.assertEqual(len(sent), 1)
                self.assertFalse(sent[0].parent.exists())
                for name in ("wlan.sqlite3", "bt.sqlite3"):
                    self.assertEqual((root / name).exists(), name in present)

    def test_all_backup_with_no_stores_does_not_transfer(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("storage.backup.subprocess.run") as run,
            self.assertRaisesRegex(FileNotFoundError, "no measurement database"),
        ):
            root = Path(directory)
            send_all_backup(
                root / "wlan.sqlite3", root / "bt.sqlite3", root / "boots.sqlite3"
            )
        run.assert_not_called()

    def test_all_backup_preserves_boots_with_and_without_radio_scans(self) -> None:
        for with_radios in (False, True):
            with (
                self.subTest(with_radios=with_radios),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                wlan, bt, registry = (
                    root / name
                    for name in ("wlan.sqlite3", "bt.sqlite3", "boots.sqlite3")
                )
                first = register_boot(registry, "first")
                register_boot(registry, "empty")
                if with_radios:
                    with Storage(wlan) as storage:
                        storage.save(replace(sample_scan(), boot=first))
                    with open_bt_database(bt) as reader:
                        save_bt_scan(reader, BtScan(0, 1, first, "success", None, ()))

                def transfer(
                    arguments: list[str],
                    *,
                    check: bool,
                    restored: Path = root / "restored",
                    expected: tuple[str, ...] = (wlan.name, bt.name)
                    if with_radios
                    else (),
                    registry_name: str = registry.name,
                ) -> subprocess.CompletedProcess[str]:
                    with tarfile.open(arguments[1]) as archive:
                        self.assertEqual(archive.getnames(), [*expected, registry_name])
                        archive.extractall(restored, filter="data")
                    with closing(sqlite3.connect(restored / registry_name)) as reader:
                        self.assertEqual(
                            reader.execute(
                                "SELECT boot_id, boot_number FROM boot "
                                "ORDER BY boot_number"
                            ).fetchall(),
                            [("first", 1), ("empty", 2)],
                        )
                    for name in expected:
                        with closing(sqlite3.connect(restored / name)) as reader:
                            self.assertEqual(
                                reader.execute(
                                    "SELECT boot_id, boot_number FROM boot"
                                ).fetchall(),
                                [("first", 1)],
                            )
                            self.assertEqual(
                                reader.execute("PRAGMA foreign_key_check").fetchall(),
                                [],
                            )
                    return subprocess.CompletedProcess(arguments, 0)

                with (
                    patch("storage.backup.shutil.which", return_value="/usr/bin/sz"),
                    patch("storage.backup.subprocess.run", side_effect=transfer),
                ):
                    self.assertEqual(send_all_backup(wlan, bt, registry), 0)
