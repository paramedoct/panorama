from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

from storage.database import (
    Layout,
    check_database,
    check_identity,
    connect_readonly,
    history_boundary,
    sync_directory,
    write_manifest,
)


def _find_sender() -> str:
    sender = shutil.which("sz")
    if sender is None:
        raise RuntimeError("sz is required; run ./3rdparty/setup-debian.sh")
    return sender


def _send_file(sender: str, path: Path) -> int:
    # Inherit the terminal for the ZMODEM protocol and receiver interaction.
    return subprocess.run([sender, str(path)], check=False).returncode


def send_file(path: Path) -> int:
    return _send_file(_find_sender(), path)


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    # Read-only mode refuses a missing source and includes committed WAL data.
    with (
        closing(connect_readonly(source)) as reader,
        closing(sqlite3.connect(destination)) as snapshot,
    ):
        reader.backup(snapshot, pages=256)
        snapshot.execute("PRAGMA journal_mode = DELETE")


def send_backup(database_path: Path, *, layout: Layout = "single") -> int:
    sender = _find_sender()
    with tempfile.TemporaryDirectory(prefix="panorama-backup-") as directory:
        snapshot = Path(directory) / database_path.name
        if layout == "monthly":
            snapshot_monthly(database_path, snapshot)
            archive = Path(directory) / f"{database_path.name}.tar"
            with tarfile.open(archive, "w:") as package:
                package.add(snapshot, arcname=database_path.name)
            snapshot = archive
        else:
            _snapshot_sqlite(database_path, snapshot)
        return _send_file(sender, snapshot)


def send_all_backup(
    wifi_path: Path, bt_path: Path, *, layout: Layout = "single"
) -> int:
    sources: list[tuple[str, Path, Layout]] = []
    for kind, path, source_layout in (
        ("wifi", wifi_path, layout),
        ("bt", bt_path, "single"),
    ):
        try:
            path.stat()
        except FileNotFoundError:
            continue
        sources.append((kind, path, source_layout))
    if not sources:
        raise FileNotFoundError("no Wi-Fi or Bluetooth database found")

    sender = _find_sender()
    distinct_names = len({path.name for _, path, _ in sources}) == len(sources)
    with tempfile.TemporaryDirectory(prefix="panorama-backup-") as directory:
        root = Path(directory)
        archive = root / "panorama-backup.tar"
        with tarfile.open(archive, "w:") as package:
            for kind, path, source_layout in sources:
                snapshot = root / kind
                if source_layout == "monthly":
                    snapshot_monthly(path, snapshot)
                else:
                    _snapshot_sqlite(path, snapshot)
                name = path.name if distinct_names else f"{kind}/{path.name}"
                package.add(snapshot, arcname=name)
        return _send_file(sender, archive)


def snapshot_monthly(source: Path, destination: Path) -> None:
    destination.mkdir()
    with history_boundary(source) as (manifest, cutoff):
        checksums: dict[str, str] = {}
        for month in manifest["months"]:
            name = f"{month}.db"
            target = destination / name
            with (
                closing(connect_readonly(source / name)) as reader,
                closing(sqlite3.connect(target)) as snapshot,
            ):
                reader.backup(snapshot, pages=256)
                snapshot.execute("PRAGMA foreign_keys = ON")
                check_identity(snapshot, manifest, month)
                with snapshot:
                    snapshot.execute(
                        "DELETE FROM observation_record WHERE scan_id > ?", (cutoff,)
                    )
                    snapshot.execute("DELETE FROM scan WHERE id > ?", (cutoff,))
                snapshot.execute("PRAGMA journal_mode = DELETE")
                check_database(snapshot)
            with target.open("rb") as stream:
                checksums[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        write_manifest(destination, manifest)
        for name in (".writer.lock", ".maintenance.lock", ".operation.lock"):
            (destination / name).touch()
        (destination / "backup.json").write_text(
            json.dumps(
                {"high_water_scan_id": cutoff, "sha256": checksums}, sort_keys=True
            )
            + "\n",
            encoding="utf-8",
        )
        sync_directory(destination)
