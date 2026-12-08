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
from hwinfo_term.model import TelemetryStore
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

    def sample(self, app, value, observed, *, accepted=None, drawn=None, check=True, **metadata):
        self.token += 1
        reading = replace(self.row, value=value, **metadata)
        with self.clock(observed if accepted is None else accepted):
            app.store.ingest(Snapshot(self.token, {reading.key: reading}),
                             observed_at=self.origin + observed, monotonic_at=observed)
        if not check:
            return None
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

    def test_create_edit_or_resume_does_not_count_an_unprocessed_pre_action_sample(self):
        for action in ("create", "edit", "resume"):
            with self.subTest(action=action):
                app = self.app(action, duration=2.0, enabled=action != "resume")
                if action == "create":
                    app.config["watches"] = []
                    app.selected_sensor = "fan"
                self.sample(app, 600.0, 9.0)
                if action != "resume":
                    with self.clock(9.0):
                        app._open_watch_form(edit=action == "edit")
                        app.watch_form["fields"] = ["500", "800", "2"]
                # This source update happened before the user action, but the
                # next UI frame has not evaluated its new sample count yet.
                self.sample(app, 400.0, 10.0, check=False)
                with self.clock(11.0):
                    if action == "resume":
                        app._toggle_watch_enabled()
                    else:
                        app._save_watch_form()
                    app._check_watches(*app.store.snapshot())
                watch = app.config["watches"][0]
                self.assertIsNone(watch["since"], "waiting for fresh evidence must exclude pre-action observations")
                self.sample(app, 400.0, 11.5)
                self.sample(app, 400.0, 12.0)
                self.assertFalse(watch["active"], "one enabled second cannot satisfy a two-second dwell")
                self.sample(app, 400.0, 13.5)
                self.assertTrue(watch["active"])
                self.assertEqual(len(app.config["events"]), 1)

    def test_resume_active_watch_does_not_clear_from_a_pre_resume_observation(self):
        app = self.app("resume-active", active=True, enabled=False)
        self.sample(app, 400.0, 9.0)
        self.sample(app, 900.0, 10.0, check=False)
        with self.clock(11.0):
            app._toggle_watch_enabled()
            app._check_watches(*app.store.snapshot())
        watch = app.config["watches"][0]
        self.assertTrue(watch["active"])
        self.assertEqual(app.config["events"], [])
        self.sample(app, 900.0, 11.5)
        self.assertFalse(watch["active"])
        self.assertEqual([event["state"] for event in app.config["events"]], ["cleared"])

    def test_resume_boundary_does_not_hide_intervening_evidence_from_other_watches(self):
        app = self.app("independent", duration=2.0, enabled=False)
        other = self.watch(id="other", duration=5.0)
        app.config["watches"].append(other)
        self.sample(app, 400.0, 7.0)
        self.sample(app, 400.0, 9.0)
        # This interrupts the already enabled watch, even though the resumed
        # watch must ignore it. A global sample-count reset would hide it.
        self.sample(app, 600.0, 10.0, check=False)
        with self.clock(11.0):
            app._toggle_watch_enabled()
            app._check_watches(*app.store.snapshot())
        self.assertIsNone(other["since"])
        self.sample(app, 400.0, 12.0)
        self.assertFalse(other["active"])
        self.assertEqual(other["since"], self.origin + 12.0)
        self.sample(app, 400.0, 14.0)
        self.assertTrue(app.config["watches"][0]["active"])
        self.assertFalse(other["active"])

    def test_create_edit_or_resume_excludes_pre_action_receipts_published_afterward(self):
        for direction, value in (("above", 900.0), ("below", 400.0)):
            for action in ("create", "edit", "resume"):
                with self.subTest(direction=direction, action=action):
                    app = self.app(f"queued-{direction}-{action}", direction=direction, duration=2.0, enabled=action != "resume")
                    if action == "create":
                        app.config["watches"] = []
                        app.selected_sensor = "fan"
                    self.sample(app, 600.0, 9.0)
                    if action != "resume":
                        with self.clock(9.0):
                            app._open_watch_form(edit=action == "edit")
                            app.watch_form["direction"] = direction
                            app.watch_form["fields"] = ["800", "500", "2"] if direction == "above" else ["500", "800", "2"]
                    with self.clock(11.0):
                        if action == "resume":
                            app._toggle_watch_enabled()
                        else:
                            app._save_watch_form()
                    # The provider returned this still-good sample before the
                    # action, but publication waited behind the store lock.
                    quality = self.sample(app, value, 10.0, accepted=11.25, drawn=11.25)
                    watch = app.config["watches"][0]
                    self.assertEqual(quality, "good")
                    self.assertIsNone(watch["since"], "a later sample count does not prove a later receipt")
                    self.sample(app, value, 11.0, accepted=11.4, drawn=11.4)
                    self.assertIsNone(watch["since"], "equal clock ticks cannot prove post-action evidence")
                    self.sample(app, value, 11.5)
                    self.sample(app, value, 12.0)
                    self.assertFalse(watch["active"])
                    self.sample(app, value, 13.5)
                    self.assertTrue(watch["active"])
                    self.assertEqual([event["state"] for event in app.config["events"]], ["triggered"])

    def test_resumed_active_watch_waits_for_a_post_action_rearm_receipt(self):
        for direction, triggered, rearmed in (("above", 900.0, 400.0), ("below", 400.0, 900.0)):
            with self.subTest(direction=direction):
                app = self.app(f"queued-active-{direction}", direction=direction, active=True, enabled=False)
                self.sample(app, triggered, 9.0)
                with self.clock(11.0):
                    app._toggle_watch_enabled()
                self.sample(app, rearmed, 10.0, accepted=11.25, drawn=11.25)
                watch = app.config["watches"][0]
                self.assertTrue(watch["active"])
                self.assertEqual(app.config["events"], [])
                self.sample(app, rearmed, 11.5)
                self.assertFalse(watch["active"])
                self.assertEqual([event["state"] for event in app.config["events"]], ["cleared"])

    def test_receipt_floor_does_not_hide_queued_breaking_evidence_from_other_watches(self):
        app = self.app("queued-independent", duration=2.0, enabled=False)
        other = self.watch(id="other", duration=5.0)
        app.config["watches"].append(other)
        self.sample(app, 400.0, 7.0)
        self.sample(app, 400.0, 9.0)
        with self.clock(11.0):
            app._toggle_watch_enabled()
        self.sample(app, 600.0, 10.0, accepted=11.25, drawn=11.25)
        self.assertIsNone(other["since"], "the queued sample still interrupts the previously enabled watch")
        self.sample(app, 400.0, 11.5)
        self.sample(app, 400.0, 13.5)
        self.assertTrue(app.config["watches"][0]["active"])
        self.assertFalse(other["active"])
        self.sample(app, 400.0, 16.5)
        self.assertTrue(other["active"])

    def test_action_boundary_uses_the_injected_provider_clock(self):
        app = self.app("injected-clock", duration=0.0, enabled=False)
        clock = [9.0]
        app.store = TelemetryStore(source_mode="demo", monotonic_clock=lambda: clock[0], wall_clock=lambda: self.origin + clock[0])
        # Match wall time for the evaluator's conservative freshness override,
        # while deliberately leaving the UI's monotonic clock in its own domain.
        with patch("hwinfo_term.tui.time.time", side_effect=lambda: self.origin + clock[0]):
            app.store.ingest(Snapshot(1, {self.row.key: replace(self.row, value=600.0)}))
            app._check_watches(*app.store.snapshot())
            clock[0] = 11.0
            app._toggle_watch_enabled()
            clock[0] = 11.25
            app.store.ingest(Snapshot(2, {self.row.key: self.row}), observed_at=self.origin + 10.0, monotonic_at=10.0)
            app._check_watches(*app.store.snapshot())
            self.assertFalse(app.config["watches"][0]["active"])
            clock[0] = 11.5
            app.store.ingest(Snapshot(3, {self.row.key: self.row}))
            app._check_watches(*app.store.snapshot())
            self.assertTrue(app.config["watches"][0]["active"])

    def test_receipt_boundary_uses_wall_time_only_when_record_has_no_monotonic_time(self):
        app = self.app("legacy-observation-clock", duration=0.0, enabled=False)
        self.sample(app, 600.0, 9.0)
        with self.clock(11.0):
            app._toggle_watch_enabled()
        for received, accepted, expected in ((10.0, 11.25, False), (11.5, 11.5, True)):
            self.sample(app, 400.0, received, accepted=accepted, check=False)
            with self.clock(accepted):
                rows, status = app.store.snapshot()
                rows[self.row.key].observed_monotonic = None
                app._check_watches(rows, status)
            self.assertEqual(app.config["watches"][0]["active"], expected)


if __name__ == "__main__":
    unittest.main()
