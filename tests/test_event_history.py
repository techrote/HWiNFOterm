"""Every watch and retained event remains reachable in a compact terminal."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG, MAX_WATCH_EVENTS, load_config, normalize, save_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


class EventHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.app.store.ingest(demo_snapshot(1))
        self.records, _ = self.app.store.snapshot()
        self.app.view = "alerts"
        self.app.config["watches"] = [
            {"id": f"watch-{index}", "sensor": "demo:cpu_temp", "label": f"CPU {index:02}",
             "above": 90.0, "below": 80.0, "duration": 1.5, "unit": "°C", "enabled": True, "active": False}
            for index in range(20)
        ]
        self.app.config["events"] = [
            {"time": f"2026-12-08T12:00:{index % 60:02}+00:00", "watch": f"watch-{index}",
             "sensor": f"removed:{index:03}", "label": f"Metric {index:03}", "state": "triggered",
             "value": 91.0, "unit": "°C", "source_mode": "demo", "direction": "above",
             "trigger": 90.0, "rearm": 80.0, "duration": 1.5}
            for index in range(100)
        ]

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def draw(self, width=40, height=10):
        canvas = Canvas(width, height)
        self.app.hits = []
        if self.app.overlay:
            self.app._draw_overlay(canvas, width, height, self.records)
        else:
            self.app._draw_alerts_page(canvas, width, height, self.records)
        for hit in self.app.hits:
            self.assertGreaterEqual(hit.x, 0)
            self.assertGreaterEqual(hit.y, 0)
            self.assertLessEqual(hit.x + hit.width, width)
            self.assertLessEqual(hit.y + hit.height, height)
        return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)

    def click(self, action, payload=None):
        hit = next(hit for hit in self.app.hits if hit.action == action and (payload is None or hit.payload == payload))
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))

    def test_minimum_height_shows_watches_and_reveals_last_selection(self):
        self.assertIn("CPU 00", self.draw())
        self.assertEqual(len([hit for hit in self.app.hits if hit.action == "watch_select"]), 3)
        self.key("end")
        self.assertIn("CPU 19", self.draw())
        self.assertTrue(any(hit.action == "watch_select" and hit.payload == 19 for hit in self.app.hits))

    def test_independent_events_view_reaches_oldest_event_and_blocks_hidden_watch_actions(self):
        self.key("tab")
        self.assertTrue(self.app.alerts_show_events)
        before = deepcopy(self.app.config["watches"])
        self.key("end")
        self.assertIn("Metric 099", self.draw())
        self.assertEqual(self.app.event_index, 99)
        self.app._handle_event(Event("text", text="x"))
        self.app._handle_event(Event("text", text=" "))
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.config["watches"], before)
        self.key("tab")
        self.assertFalse(self.app.alerts_show_events)
        self.assertEqual(self.app.watch_index, 0)

    def test_events_support_page_boundary_and_wheel_navigation(self):
        self.key("tab")
        self.key("end")
        self.key("pageup")
        self.assertEqual(self.app.event_index, 93)
        self.app._handle_event(Event("mouse", action="wheel", wheel=1, x=5, y=6))
        self.assertEqual(self.app.event_index, 90)
        self.key("home")
        self.key("pagedown")
        self.assertEqual(self.app.event_index, 6)
        self.draw()
        self.assertTrue(any(hit.action == "event_open" and hit.payload == 6 for hit in self.app.hits))

    def test_pointer_toggle_and_detail_keep_all_actions_inside_small_dialog(self):
        self.draw()
        self.click("command", "alerts.toggle_events")
        self.draw()
        self.click("event_open", 0)
        self.assertEqual(self.app.overlay, "event_detail")
        first = self.draw()
        self.assertIn("TRIGGERED", first)
        self.assertIn("[History Enter]", first)
        self.assertIn("[Close Esc]", first)
        self.key("end")
        last = self.draw()
        self.assertIn("SIMULATED DEMO", last)
        self.assertIn("Continuous duration: 1.5 s", last)
        self.click("event_close")
        self.assertIsNone(self.app.overlay)
        self.assertTrue(self.app.alerts_show_events)

    def test_opening_history_from_removed_sensor_event_preserves_that_sensor(self):
        self.key("tab")
        self.key("end")
        self.key("enter")
        self.key("enter")
        self.assertEqual(self.app.view, "history")
        self.assertEqual(self.app.selected_sensor, "removed:099")
        canvas = Canvas(80, 24)
        self.app._draw_history_page(canvas, 80, 24, self.records)
        self.assertEqual(self.app.selected_sensor, "removed:099")
        text = "\n".join("".join(cell.char for cell in row) for row in canvas.cells)
        self.assertIn("removed:099", text)
        self.assertIn("MISSING", text)

    def test_new_event_preserves_selected_old_event_and_open_detail(self):
        self.key("tab")
        self.app.event_index = 50
        selected = self.app.config["events"][50]
        self.key("enter")
        detail = deepcopy(self.app.event_detail)
        self.app._add_event(self.app.config["watches"][0], "cleared", 79.0, self.records["demo:cpu_temp"])
        self.assertEqual(len(self.app.config["events"]), 101)
        self.assertIs(self.app.config["events"][self.app.event_index], selected)
        self.assertEqual(self.app.event_index, 51)
        self.assertEqual(self.app.event_detail, detail)

    def test_context_snapshot_survives_watch_edits_and_config_round_trip(self):
        watch = {"id": "fan", "sensor": "demo:fan", "label": "Cooling fan", "above": 800.0,
                 "below": 500.0, "direction": "below", "duration": 3.0, "unit": "RPM"}
        self.app._add_event(watch, "triggered", 400.0, self.records["demo:fan"])
        event = deepcopy(self.app.config["events"][0])
        watch.update(above=1.0, below=.5, direction="above", duration=0.0, unit="V")
        save_config(self.path, self.app.config)
        restored, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(restored["events"][0], event)
        self.assertEqual(event["unit"], "RPM")
        self.assertEqual(event["source_mode"], "demo")
        self.assertEqual((event["trigger"], event["rearm"], event["duration"]), (500.0, 800.0, 3.0))

    def test_loaded_full_event_log_drops_only_oldest_entry_when_new_event_arrives(self):
        template = self.app.config["events"][0]
        before = [dict(template, watch=f"watch-{index}", label=f"Event {index}") for index in range(MAX_WATCH_EVENTS)]
        loaded, error = normalize(dict(deepcopy(DEFAULT_CONFIG), events=before))
        self.assertIsNone(error)
        self.assertEqual(len(loaded["events"]), MAX_WATCH_EVENTS)
        self.app.config["events"] = loaded["events"]
        self.app._add_event(self.app.config["watches"][0], "cleared", 79.0, self.records["demo:cpu_temp"])
        self.assertEqual(len(self.app.config["events"]), MAX_WATCH_EVENTS)
        self.assertEqual(self.app.config["events"][1:], before[:-1])

    def test_legacy_event_and_bad_optional_context_keep_valid_observation(self):
        legacy = {"time": "2026-12-08", "watch": "id", "sensor": "key", "label": "CPU", "state": "triggered", "value": 90.0}
        broken = dict(legacy, unit=[], direction=[], source_mode={}, trigger=float("nan"), rearm=True, duration=-1)
        config, _ = normalize(dict(deepcopy(DEFAULT_CONFIG), events=[legacy, broken]))
        self.assertEqual(config["events"], [legacy, legacy])
        self.assertEqual(normalize(config)[0], config)

    def test_event_detail_consumes_text_commands_and_accepts_emergency_exit(self):
        self.app._open_event_detail(0)
        self.app._handle_event(Event("text", text="q"))
        self.assertFalse(self.app.quit_requested)
        self.assertEqual(self.app.overlay, "event_detail")
        for event in (Event("key", key="ctrl+c"), Event("key", key="ctrl+d"), Event("eof")):
            self.app.quit_requested = False
            self.app._handle_event(event)
            self.assertTrue(self.app.quit_requested)


if __name__ == "__main__":
    unittest.main()
