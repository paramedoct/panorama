from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

from storage.database import connect_readonly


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


def send_backup(database_path: Path) -> int:
    sender = _find_sender()
    with tempfile.TemporaryDirectory(prefix="panorama-backup-") as directory:
        snapshot = Path(directory) / database_path.name
        _snapshot_sqlite(database_path, snapshot)
        return _send_file(sender, snapshot)


def send_all_backup(wifi_path: Path, bt_path: Path, boot_path: Path) -> int:
    sources: list[tuple[str, Path]] = []
    # Snapshot the registry last so it includes any boots referenced by the radios.
    for kind, path in (("wifi", wifi_path), ("bt", bt_path), ("boots", boot_path)):
        try:
            path.stat()
        except FileNotFoundError:
            continue
        sources.append((kind, path))
    if not sources:
        raise FileNotFoundError("no measurement database found")

    sender = _find_sender()
    distinct_names = len({path.name for _, path in sources}) == len(sources)
    with tempfile.TemporaryDirectory(prefix="panorama-backup-") as directory:
        root = Path(directory)
        archive = root / "panorama-backup.tar"
        with tarfile.open(archive, "w:") as package:
            for kind, path in sources:
                snapshot = root / kind
                _snapshot_sqlite(path, snapshot)
                name = path.name if distinct_names else f"{kind}/{path.name}"
                package.add(snapshot, arcname=name)
        return _send_file(sender, archive)
