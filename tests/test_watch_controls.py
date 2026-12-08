"""Threshold direction, pause/edit semantics, and unit-change safeguards."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG, normalize
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


class WatchControlsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = deepcopy(DEFAULT_CONFIG)
        config["watches"] = [{
            "id": "fan-watch", "sensor": "demo:fan", "label": "Cooling fan",
            "above": 800.0, "below": 500.0, "direction": "below", "duration": 2.0,
            "unit": "RPM", "kind": "fan", "enabled": True, "active": False, "since": None,
        }]
        self.app = TUIApp(Path(directory.name), config, demo=True)
        self.app._save = Mock()
        self.watch = self.app.config["watches"][0]
        self.reading = demo_snapshot(1).readings["demo:fan"]
        self.sequence = 0
        self.app.view = "alerts"

    def sample(self, value, at, **reading_changes):
        self.sequence += 1
        reading = replace(self.reading, value=value, **reading_changes)
        with patch("hwinfo_term.tui.time.time", return_value=at), patch("hwinfo_term.tui.time.monotonic", return_value=at):
            self.app.store.ingest(Snapshot(self.sequence, {reading.key: reading}), observed_at=at)
            self.app._check_watches(*self.app.store.snapshot())

    def test_low_value_watch_obeys_duration_and_rearm_hysteresis(self):
        self.sample(400.0, 100.0)
        self.sample(600.0, 101.0)
        self.assertIsNone(self.watch["since"])
        self.sample(400.0, 102.0)
        self.sample(400.0, 103.0)
        self.assertFalse(self.watch["active"])
        self.sample(400.0, 104.0)
        self.assertTrue(self.watch["active"])
        self.sample(700.0, 105.0)
        self.assertTrue(self.watch["active"])
        self.sample(800.0, 106.0)
        self.assertFalse(self.watch["active"])
        self.assertEqual([event["state"] for event in self.app.config["events"]], ["cleared", "triggered"])

    def test_equal_low_trigger_and_rearm_do_not_chatter(self):
        self.watch.update(above=500.0, duration=0.0)
        self.sample(500.0, 100.0)
        self.sample(500.0, 101.0)
        self.assertTrue(self.watch["active"])
        self.assertEqual(len(self.app.config["events"]), 1)
        self.sample(501.0, 102.0)
        self.assertFalse(self.watch["active"])

    def test_pausing_pending_watch_restarts_duration_after_resume(self):
        self.sample(400.0, 100.0)
        self.app._handle_event(Event("text", text=" "))
        self.assertFalse(self.watch["enabled"])
        self.assertIsNone(self.watch["since"])
        self.sample(400.0, 104.0)
        self.assertFalse(self.watch["active"])
        with patch("hwinfo_term.tui.time.time", return_value=104.5), patch("hwinfo_term.tui.time.monotonic", return_value=104.5):
            self.app._handle_event(Event("text", text=" "))
        self.sample(400.0, 105.0)
        self.assertFalse(self.watch["active"])
        self.sample(400.0, 107.0)
        self.assertTrue(self.watch["active"])

    def test_pausing_active_watch_never_fabricates_a_clear_event(self):
        self.watch["duration"] = 0.0
        self.sample(400.0, 100.0)
        self.app._toggle_watch_enabled()
        self.sample(900.0, 101.0)
        self.assertTrue(self.watch["active"])
        self.assertEqual([event["state"] for event in self.app.config["events"]], ["triggered"])
        with patch("hwinfo_term.tui.time.time", return_value=101.5), patch("hwinfo_term.tui.time.monotonic", return_value=101.5):
            self.app._toggle_watch_enabled()
        self.sample(900.0, 102.0)
        self.assertFalse(self.watch["active"])

    def test_unit_or_kind_change_cannot_trigger_or_clear_a_bound_watch(self):
        self.watch["duration"] = 0.0
        self.sample(1.2, 100.0, unit="V", kind="voltage")
        self.assertFalse(self.watch["active"])
        self.sample(400.0, 101.0)
        self.assertTrue(self.watch["active"])
        self.sample(900.0, 102.0, kind="clock")
        self.assertTrue(self.watch["active"])
        self.assertEqual(len(self.app.config["events"]), 1)

    def test_legacy_watch_without_unit_metadata_remains_supported(self):
        self.watch.pop("unit")
        self.watch.pop("kind")
        self.watch["duration"] = 0.0
        self.sample(400.0, 100.0)
        self.assertTrue(self.watch["active"])

    def test_edit_preserves_identity_and_pause_and_restarts_state(self):
        self.watch.update(enabled=False, active=True)
        self.app._handle_event(Event("key", key="enter"))
        self.assertEqual(self.app.overlay, "watch_form")
        self.assertEqual(self.app.watch_form["fields"], ["500", "800", "2"])
        self.app.watch_form["fields"] = ["300", "900", "1"]
        self.app._save_watch_form()
        watch = self.app.config["watches"][0]
        self.assertEqual(watch["id"], "fan-watch")
        self.assertEqual((watch["below"], watch["above"], watch["duration"]), (300.0, 900.0, 1.0))
        self.assertFalse(watch["active"])
        self.assertFalse(watch["enabled"])
        self.assertEqual(watch["unit"], "RPM")

    def test_editing_legacy_watch_offline_does_not_bind_unknown_unit(self):
        self.watch.pop("unit")
        self.watch.pop("kind")
        self.app._open_watch_form(edit=True)
        self.app._save_watch_form()
        self.assertNotIn("unit", self.app.config["watches"][0])
        self.assertNotIn("kind", self.app.config["watches"][0])

    def test_new_fan_watch_defaults_below_and_direction_toggle_swaps_bounds(self):
        self.sample(1000.0, 100.0)
        self.app.selected_sensor = self.reading.key
        self.app._open_watch_form()
        self.assertEqual(self.app.watch_form["direction"], "below")
        before = self.app.watch_form["fields"][:2]
        self.app._handle_event(Event("text", text="d"))
        self.assertEqual(self.app.watch_form["direction"], "above")
        self.assertEqual(self.app.watch_form["fields"][:2], before[::-1])
        self.app._save_watch_form()
        self.assertEqual(self.app.config["watches"][-1]["direction"], "above")

    def test_invalid_edit_preserves_existing_watch(self):
        before = deepcopy(self.watch)
        self.app._open_watch_form(edit=True)
        for values in (["900", "300", "0"], ["nan", "900", "0"], ["300", "900", "-1"]):
            self.app.watch_form["fields"] = values
            self.app._save_watch_form()
            self.assertEqual(self.watch, before)
            self.assertEqual(self.app.overlay, "watch_form")

    def test_watch_controls_fit_minimum_terminal_without_overlapping_fields(self):
        self.app._open_watch_form(edit=True)
        self.app.hits = []
        self.app._draw_watch_form(Canvas(40, 10), 40, 10)
        hits = [hit for hit in self.app.hits if hit.action in {"watch_field", "watch_direction", "watch_save", "watch_cancel"}]
        self.assertEqual(len(hits), 6)
        self.assertTrue(all(hit.x >= 0 and hit.y >= 0 and hit.x + hit.width <= 40 and hit.y < 10 for hit in hits))
        fields = [hit for hit in hits if hit.action == "watch_field"]
        self.assertEqual(len({hit.y for hit in fields}), 3)
        buttons = [hit for hit in hits if hit.action in {"watch_save", "watch_cancel"}]
        self.assertTrue(all(button.y > fields[-1].y for button in buttons))

    def test_replay_never_evaluates_thresholds(self):
        self.app.store = TelemetryStore(source_mode="replay")
        self.watch["duration"] = 0.0
        self.sample(400.0, 100.0)
        self.assertFalse(self.watch["active"])
        self.assertEqual(self.app.config["events"], [])

    def test_watch_configuration_preserves_legacy_and_new_contracts(self):
        config, error = normalize(dict(DEFAULT_CONFIG, watches=[self.watch]))
        self.assertIsNone(error)
        self.assertEqual(config["watches"][0]["direction"], "below")
        self.assertEqual(config["watches"][0]["kind"], "fan")
        legacy = dict(self.watch)
        for field in ("direction", "enabled", "unit", "kind"):
            legacy.pop(field)
        config, error = normalize(dict(DEFAULT_CONFIG, watches=[legacy]))
        self.assertIsNone(error)
        self.assertEqual(config["watches"][0]["direction"], "above")
        self.assertTrue(config["watches"][0]["enabled"])
        self.assertNotIn("unit", config["watches"][0])


if __name__ == "__main__":
    unittest.main()
