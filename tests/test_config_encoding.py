"""Optional UTF-8 signatures must not discard usable configuration or backups."""

import codecs
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config, save_config


class ConfigurationEncodingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-config-encoding-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.primary = self.directory / "config.json"
        self.backup = self.directory / "config.json.bak"

    def signed(self, document):
        return json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8-sig")

    def test_signed_primary_is_used_without_warning_or_read_time_rewrites(self):
        primary = self.signed({"version": 1, "poll_interval": 2.5, "pinned": ["cpu"], "filter_text": "label:温度🔥"})
        backup = self.signed({"version": 1, "poll_interval": 4.0, "pinned": ["older"]})
        self.primary.write_bytes(primary)
        self.backup.write_bytes(backup)
        config, warning = load_config(self.directory)
        self.assertIsNone(warning)
        self.assertEqual((config["poll_interval"], config["pinned"], config["filter_text"]), (2.5, ["cpu"], "label:温度🔥"))
        self.assertEqual(self.primary.read_bytes(), primary)
        self.assertEqual(self.backup.read_bytes(), backup)

    def test_signed_backup_recovers_and_survives_saving_over_a_damaged_primary(self):
        damaged = b"{damaged"
        backup = self.signed({"version": 1, "poll_interval": 3.5, "pinned": ["cpu"]})
        self.primary.write_bytes(damaged)
        self.backup.write_bytes(backup)
        config, warning = load_config(self.directory)
        self.assertIn("Recovered configuration from backup", warning)
        self.assertEqual((config["poll_interval"], config["pinned"]), (3.5, ["cpu"]))
        self.assertEqual(self.primary.read_bytes(), damaged)
        self.assertEqual(self.backup.read_bytes(), backup)
        config["pinned"] = ["gpu"]
        save_config(self.directory, config)
        self.assertEqual(load_config(self.directory)[0]["pinned"], ["gpu"])
        self.assertEqual(self.backup.read_bytes(), backup)

    def test_valid_signed_primary_is_preserved_verbatim_as_the_previous_backup(self):
        previous = self.signed({"version": 1, "poll_interval": 2.5, "pinned": ["cpu"], "unknown_metadata": "温度🔥"})
        self.primary.write_bytes(previous)
        self.backup.write_bytes(b'{"version":1,"pinned":["older"]}')
        config = deepcopy(DEFAULT_CONFIG)
        config["pinned"] = ["gpu"]
        save_config(self.directory, config)
        self.assertEqual(self.backup.read_bytes(), previous)
        self.assertFalse(self.primary.read_bytes().startswith(codecs.BOM_UTF8))
        restored, warning = load_config(self.directory)
        self.assertIsNone(warning)
        self.assertEqual(restored["pinned"], ["gpu"])
        self.assertEqual(list(self.directory.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
