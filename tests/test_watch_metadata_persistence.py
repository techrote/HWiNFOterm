"""Persisted metadata guards retain the reading identity accepted by sessions."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.config import DEFAULT_CONFIG, load_config, normalize, save_config
from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.sessions import SessionError, SessionReader, SessionWriter
from hwinfo_term.tui import TUIApp


class WatchMetadataPersistenceTests(unittest.TestCase):
    def raw_config(self, unit, kind):
        config = deepcopy(DEFAULT_CONFIG)
        config["sensor_kind"] = kind
        config["watches"] = [{
            "id": "guarded", "sensor": "reading", "label": "Bound reading",
            "above": 80.0, "below": 50.0, "duration": 0.0, "active": True,
            "enabled": True, "direction": "above", "unit": unit, "kind": kind,
        }]
        config["events"] = [{"watch": "guarded", "sensor": "reading", "state": "triggered",
                             "value": 90.0, "unit": unit}]
        return config

    def row(self, unit, kind, value=40.0):
        return Reading("reading", 1, 0, 1, "Imported device", "Bound reading", unit, kind,
                       value, None, None, None)

    def test_accepted_session_metadata_survives_selection_watch_and_event_reload(self):
        for unit, kind in (("u" * 33, "k" * 33), ("u" * 128, "k" * 64),
                           ("温" * 128, "🔥" * 64), ("", "temperature")):
            with self.subTest(unit_length=len(unit), kind_length=len(kind)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "session.jsonl"
                with SessionWriter(path, "HWiNFO-SM2", 0.75, 5.0) as writer:
                    writer.snapshot(Snapshot(1, {"reading": self.row(unit, kind)}), 0.0,
                                    1_700_000_000.0, "connected", True)
                    writer.finish(1.0, "complete")
                with SessionReader(path) as reader:
                    events = list(reader)
                reading = events[0].snapshot.readings["reading"]
                config, warning = normalize(self.raw_config(reading.unit, reading.kind))
                self.assertIsNone(warning)
                save_config(root / "state", config)
                restored, warning = load_config(root / "state")
                self.assertIsNone(warning)
                self.assertEqual(restored["sensor_kind"], kind)
                self.assertEqual(restored["watches"][0].get("unit"), unit)
                self.assertEqual(restored["watches"][0].get("kind"), kind)
                self.assertEqual(restored["events"][0].get("unit"), unit)

    def test_restart_cannot_clear_an_active_watch_using_a_different_long_unit_or_kind(self):
        unit, kind = "u" * 128, "k" * 64
        for field, different in (("unit", unit[:-1] + "x"), ("kind", kind[:-1] + "x")):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                raw = self.raw_config(unit, kind)
                raw["events"] = []
                save_config(root, raw)
                restored, warning = load_config(root)
                self.assertIsNone(warning)
                app = TUIApp(root, restored, demo=True, colour_mode="mono")
                watch = app.config["watches"][0]
                expected = self.row(unit, kind)
                for token, reading in ((1, replace(expected, **{field: different})), (2, expected)):
                    with patch("hwinfo_term.tui.time.time", return_value=1_700_000_000.0 + token), \
                            patch("hwinfo_term.tui.time.monotonic", return_value=float(token)):
                        app.store.ingest(Snapshot(token, {reading.key: reading}))
                        app._check_watches(*app.store.snapshot())
                    if token == 1:
                        self.assertTrue(watch["active"], "a dropped guard must not broaden the rearm condition")
                        self.assertEqual(app.config["events"], [])
                self.assertFalse(watch["active"])
                self.assertEqual([event["state"] for event in app.config["events"]], ["cleared"])
                self.assertEqual(app.config["events"][0]["unit"], unit)

    def test_invalid_explicit_binding_rejects_watch_instead_of_removing_its_guard(self):
        for field, value in (("unit", "u" * 129), ("kind", "k" * 65),
                             ("unit", None), ("kind", []), ("unit", "\ud800"), ("kind", "\udfff")):
            with self.subTest(field=field, value_type=type(value).__name__):
                raw = self.raw_config("C", "temperature")
                raw["watches"][0][field] = value
                config, warning = normalize(raw)
                self.assertEqual(config["watches"], [])
                self.assertIn(field, warning or "")

    def test_invalid_catalogue_kind_is_rejected_without_truncation(self):
        for value in ("k" * 65, "\ud800", None):
            with self.subTest(value_type=type(value).__name__):
                raw = deepcopy(DEFAULT_CONFIG)
                raw["sensor_kind"] = value
                config, warning = normalize(raw)
                self.assertEqual(config["sensor_kind"], "all")
                self.assertIn("sensor_kind", warning or "")

    def test_legacy_watches_without_metadata_bindings_remain_supported(self):
        raw = self.raw_config("C", "temperature")
        del raw["watches"][0]["unit"]
        del raw["watches"][0]["kind"]
        config, warning = normalize(raw)
        self.assertIsNone(warning)
        self.assertEqual(len(config["watches"]), 1)
        self.assertNotIn("unit", config["watches"][0])
        self.assertNotIn("kind", config["watches"][0])

    def test_session_metadata_bounds_still_reject_the_first_overlong_character(self):
        for unit, kind in (("u" * 129, "temperature"), ("C", "k" * 65)):
            with self.subTest(unit_length=len(unit), kind_length=len(kind)), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "invalid.jsonl"
                with SessionWriter(path, "HWiNFO-SM2", 0.75, 5.0) as writer:
                    writer.snapshot(Snapshot(1, {"reading": self.row(unit, kind)}), 0.0,
                                    1_700_000_000.0, "connected", True)
                    writer.finish(1.0, "complete")
                with self.assertRaises(SessionError), SessionReader(path) as reader:
                    list(reader)


if __name__ == "__main__":
    unittest.main()
