from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from radio.wlan.database import Storage
from radio.wlan.parser import parse_scan
from storage.sqlite import connect_readonly
from tests.helpers import observation_history, sample_scan


class WifiGenerationTests(unittest.TestCase):
    def test_scan_storage_restart_and_dictionary_reuse(self) -> None:
        item = parse_scan(
            b"BSS aa:bb:cc:dd:ee:ff\n\tfreq: 5180\n\tSSID: example\n"
            b"\tHT capabilities:\n\tVHT capabilities:\n\tHE capabilities:\n"
        )[0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history"
            with Storage(path) as storage:
                storage.save(sample_scan(item))
                storage.save(sample_scan(replace(item, wifi_generations=(6, 4, 5, 6))))
                storage.save(sample_scan(replace(item, wifi_generations=(4,))))
                storage.save(sample_scan(replace(item, wifi_generations=None)))
            with Storage(path) as storage:
                storage.save(sample_scan(item))
            rows = observation_history(path)
            self.assertEqual(
                [row["wifi_generation"] for row in rows], [6, None, 4, 6, 6]
            )
            self.assertEqual(
                [
                    json.loads(str(row["wifi_generations_json"]))
                    if row["wifi_generations_json"] is not None
                    else None
                    for row in rows
                ],
                [[4, 5, 6], None, [4], [4, 5, 6], [4, 5, 6]],
            )
            with closing(connect_readonly(path)) as reader:
                self.assertEqual(
                    reader.execute("SELECT count(*) FROM wifi_info").fetchone(),
                    (2,),
                )
                self.assertEqual(
                    reader.execute("PRAGMA foreign_key_check").fetchall(), []
                )
