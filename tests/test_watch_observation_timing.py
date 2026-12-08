"""Threshold dwell comes from accepted observations and survives state reloads."""

import tempfile
import unittest
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.tui import TUIApp


class WatchObservationTimingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-watch-clock-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.origin = 1_700_000_000.0
        self.token = 0
        self.row = Reading("fan", 1, 0, 1, "Cooling", "Fan", "RPM", "fan", 400.0, None, None, None)

    def watch(self, **changes):
        return dict({
            "id": "fan-watch", "sensor": "fan", "label": "Fan", "above": 800.0, "below": 500.0,
            "direction": "below", "duration": 5.0, "unit": "RPM", "kind": "fan",
            "enabled": True, "active": False, "since": None,
        }, **changes)

    def app(self, name, **watch_changes):
        config = deepcopy(DEFAULT_CONFIG)
        config["watches"] = [self.watch(**watch_changes)]
        return TUIApp(self.directory / name, config, demo=True, colour_mode="mono")

    def reload(self, app):
        config, warning = load_config(app.state_dir)
        self.assertIsNone(warning)
        return TUIApp(app.state_dir, config, demo=True, colour_mode="mono")

    @contextmanager
    def clock(self, at):
        with patch("hwinfo_term.tui.time.time", return_value=self.origin + at), \
                patch("hwinfo_term.tui.time.monotonic", return_value=at):
            yield

    def sample(self, app, value, observed, *, drawn=None, **metadata):
        self.token += 1
        reading = replace(self.row, value=value, **metadata)
        with self.clock(observed):
            app.store.ingest(Snapshot(self.token, {reading.key: reading}),
                             observed_at=self.origin + observed, monotonic_at=observed)
        with self.clock(observed if drawn is None else drawn):
            rows, status = app.store.snapshot()
            app._check_watches(rows, status)
            return app.store.quality(rows[reading.key])

    def test_delayed_processing_cannot_supply_unobserved_above_or_below_trigger_duration(self):
        for direction, value in (("above", 900.0), ("below", 400.0)):
            with self.subTest(direction=direction):
                app = self.app(direction, direction=direction)
                self.sample(app, value, 100.0)
                self.sample(app, value, 102.0)
                quality = self.sample(app, value, 104.0, drawn=107.0)
                self.assertEqual(quality, "good", "the last sample is recent enough to expose UI-clock drift")
                watch = app.config["watches"][0]
                self.assertFalse(watch["active"], "four observed seconds cannot establish a five-second dwell")
                self.assertEqual(app.config["events"], [])
                self.sample(app, value, 107.5)
                self.assertTrue(watch["active"])
                self.assertEqual([event["state"] for event in app.config["events"]], ["triggered"])

    def test_delayed_first_frame_does_not_shift_the_observation_start_time(self):
        for direction, value in (("above", 900.0), ("below", 400.0)):
            with self.subTest(direction=direction):
                app = self.app(direction, direction=direction)
                self.sample(app, value, 100.0, drawn=101.0)
                watch = app.config["watches"][0]
                self.assertEqual(watch["since"], self.origin + 100.0)
                self.sample(app, value, 102.0)
                self.sample(app, value, 105.0)
                self.assertTrue(watch["active"], "five observed seconds should satisfy the dwell")
                self.assertEqual(len(app.config["events"]), 1)

    def test_pending_duration_is_recollected_after_a_real_save_and_app_restart(self):
        app = self.app("restart")
        self.sample(app, 400.0, 100.0)
        self.sample(app, 400.0, 103.0)
        self.assertFalse(app.config["watches"][0]["active"])
        self.assertIsNotNone(app.config["watches"][0]["since"])
        restored = self.reload(app)
        watch = restored.config["watches"][0]
        self.assertIsNone(watch["since"])
        for at in (1000.0, 1002.0, 1004.0):
            self.sample(restored, 400.0, at)
            self.assertFalse(watch["active"])
        self.sample(restored, 400.0, 1005.0)
        self.assertTrue(watch["active"])
        self.assertEqual([event["state"] for event in restored.config["events"]], ["triggered"])

    def test_paused_active_state_survives_restart_and_only_fresh_rearm_clears_it(self):
        app = self.app("paused", active=True, enabled=False)
        self.assertTrue(app._save())
        restored = self.reload(app)
        watch = restored.config["watches"][0]
        self.assertFalse(watch["enabled"])
        self.sample(restored, 900.0, 100.0)
        self.assertTrue(watch["active"])
        self.assertEqual(restored.config["events"], [])
        with self.clock(100.0):
            restored._toggle_watch_enabled()
            restored._check_watches(*restored.store.snapshot())
        self.assertTrue(watch["active"])
        self.assertEqual(restored.config["events"], [])
        self.sample(restored, 900.0, 101.0)
        self.assertFalse(watch["active"])
        self.assertEqual([event["state"] for event in restored.config["events"]], ["cleared"])

    def test_unit_or_kind_interruption_restarts_the_pending_window(self):
        for change in ({"unit": "Hz"}, {"kind": "clock"}):
            with self.subTest(change=change):
                app = self.app(next(iter(change)))
                self.sample(app, 400.0, 100.0)
                self.sample(app, 400.0, 101.0, **change)
                self.assertIsNone(app.config["watches"][0]["since"])
                for at in (102.0, 104.0, 106.0):
                    self.sample(app, 400.0, at)
                    self.assertFalse(app.config["watches"][0]["active"])
                self.sample(app, 400.0, 107.0)
                self.assertTrue(app.config["watches"][0]["active"])
                self.assertEqual(len(app.config["events"]), 1)

    def test_direction_edit_persists_new_bounds_and_requires_a_new_trigger_window(self):
        app = self.app("direction", active=True, duration=2.0)
        self.sample(app, 400.0, 100.0)
        with self.clock(100.0):
            app._open_watch_form(edit=True)
            app._toggle_watch_direction()
            app._save_watch_form()
        watch = app.config["watches"][0]
        self.assertEqual((watch["id"], watch["direction"], watch["above"], watch["below"]),
                         ("fan-watch", "above", 800.0, 500.0))
        self.assertFalse(watch["active"])
        self.assertEqual(app.config["events"], [])
        restored = self.reload(app)
        self.sample(restored, 900.0, 200.0)
        self.sample(restored, 900.0, 201.0)
        self.assertFalse(restored.config["watches"][0]["active"])
        self.sample(restored, 900.0, 202.0)
        event = restored.config["events"][0]
        self.assertEqual((event["state"], event["direction"], event["trigger"], event["rearm"]),
                         ("triggered", "above", 800.0, 500.0))


if __name__ == "__main__":
    unittest.main()
