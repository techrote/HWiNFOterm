"""Numeric editors preserve float values and never silently change input syntax."""

import math
import sys
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class NumericEditorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)
        self.app.store.ingest(demo_snapshot(1))
        self.app.config["watches"] = [{
            "id": "precision", "sensor": "demo:cpu_temp", "label": "Precision",
            "above": 1.2345678901234567, "below": 1.1234567890123457, "duration": .1234567890123456,
            "direction": "above", "enabled": True, "active": False, "since": None,
        }]

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def type(self, text):
        for character in text:
            self.app._handle_event(Event("text", text=character))

    def test_opening_and_saving_a_watch_preserves_exact_thresholds_and_duration(self):
        expected = {key: self.app.config["watches"][0][key] for key in ("above", "below", "duration")}
        self.app._open_watch_form(edit=True)
        self.app._save_watch_form()
        restored, error = load_config(self.path)
        self.assertIsNone(error)
        for key, value in expected.items():
            self.assertEqual(self.app.config["watches"][0][key].hex(), value.hex())
            self.assertEqual(restored["watches"][0][key].hex(), value.hex())

    def test_editor_round_trip_keeps_extremes_subnormals_and_signed_zero(self):
        for above, below in ((sys.float_info.max, -sys.float_info.max), (5e-324, -5e-324),
                             (0.0, -0.0), (-1e300, -sys.float_info.max)):
            with self.subTest(above=above, below=below):
                self.app.config["watches"][0].update(above=above, below=below)
                self.app._open_watch_form(edit=True)
                self.assertTrue(all(len(value) <= 24 for value in self.app.watch_form["fields"]))
                self.app._save_watch_form()
                result = self.app.config["watches"][0]
                self.assertEqual(result["above"].hex(), above.hex())
                self.assertEqual(result["below"].hex(), below.hex())

    def test_typing_negative_exponents_preserves_both_minus_signs(self):
        self.app._open_watch_form(edit=True)
        self.key("ctrl+a")
        self.type("-1e-3")
        self.assertEqual(self.app.watch_form["fields"][0], "-1e-3")
        self.key("down")
        self.key("ctrl+a")
        self.type("-2e-3")
        self.assertEqual(self.app.watch_form["fields"][1], "-2e-3")
        self.key("ctrl+s")
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.config["watches"][0]["above"], -.001)
        self.assertEqual(self.app.config["watches"][0]["below"], -.002)

    def test_malformed_numeric_draft_is_rejected_without_silently_repairing_it(self):
        before = deepcopy(self.app.config["watches"])
        self.app._open_watch_form(edit=True)
        self.key("ctrl+a")
        self.type("1e--3")
        self.assertEqual(self.app.watch_form["fields"][0], "1e--3")
        self.key("ctrl+s")
        self.assertEqual(self.app.overlay, "watch_form")
        self.assertEqual(self.app.config["watches"], before)

    def test_compact_watch_fields_show_every_round_trip_numeric_character(self):
        self.app.config["watches"][0].update(above=sys.float_info.max, below=-sys.float_info.max)
        self.app._open_watch_form(edit=True)
        values = self.app.watch_form["fields"]
        self.assertEqual(len(values[1]), 24)
        self.app.hits = []
        canvas = Canvas(40, 10)
        self.app._draw_watch_form(canvas, 40, 10)
        text = screen(canvas)
        for value in values:
            self.assertIn(value, text)
        self.assertIn("Trig ≥", text)
        self.assertIn("Reset≤", text)
        self.assertIn("For s", text)
        self.assertTrue(all(0 <= hit.x and hit.x + hit.width <= 40 and 0 <= hit.y and hit.y + hit.height <= 10
                            for hit in self.app.hits))

    def test_extreme_finite_sensor_value_has_saveable_default_watch_bounds(self):
        reading = replace(demo_snapshot(1).readings["demo:cpu_temp"], kind="voltage", unit="V", value=sys.float_info.max)
        self.app.store.ingest(Snapshot(2, {reading.key: reading}))
        self.app.selected_sensor = reading.key
        self.app._open_watch_form()
        trigger, rearm, duration = map(float, self.app.watch_form["fields"])
        self.assertTrue(all(math.isfinite(value) for value in (trigger, rearm, duration)))
        self.assertGreaterEqual(trigger, rearm)
        self.app._save_watch_form()
        self.assertIsNone(self.app.overlay)
        self.assertEqual(len(self.app.config["watches"]), 2)

    def test_ascii_watch_and_event_controls_preserve_inclusive_comparisons(self):
        self.app.ascii_only = True
        for direction, trigger, rearm in (("above", ">=", "<="), ("below", "<=", ">=")):
            self.app.config["watches"][0]["direction"] = direction
            self.app._open_watch_form(edit=True)
            canvas = Canvas(40, 10, ascii_only=True)
            self.app._draw_watch_form(canvas, 40, 10)
            text = screen(canvas)
            self.assertIn("Trig" + trigger, text)
            self.assertIn("Arm" + rearm, text)
            self.app.event_detail = {"direction": direction, "trigger": 10, "rearm": 5}
            canvas = Canvas(80, 24, ascii_only=True)
            self.app._draw_event_detail(canvas, 80, 24)
            text = screen(canvas)
            self.assertIn("Trigger: " + trigger, text)
            self.assertIn("Rearm: " + rearm, text)

    def test_pasted_numeric_values_are_normalized_to_visible_round_trip_text(self):
        self.app._open_watch_form(edit=True)
        for text in ("-1e-3", "１２.５", "-1.7976931348623157e308"):
            self.app._handle_event(Event("paste", text=text))
            value = self.app.watch_form["fields"][0]
            self.assertTrue(value.isascii())
            self.assertLessEqual(len(value), 24)
            self.assertEqual(float(value).hex(), float(text).hex())
            self.assertEqual(self.app.overlay, "watch_form")

    def test_unrelated_live_settings_apply_preserves_full_poll_and_stale_values(self):
        poll, stale = 1.2345678901234567, 7.123456789012345
        self.app.config.update(poll_interval=poll, stale_after=stale)
        self.app._open_settings()
        self.app.settings_draft["ascii"] = True
        self.key("enter")
        self.assertTrue(self.app.ascii_only)
        self.assertEqual(self.app.reader.interval.hex(), poll.hex())
        self.assertEqual(self.app.store.stale_after.hex(), stale.hex())
        restored, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(restored["poll_interval"].hex(), poll.hex())
        self.assertEqual(restored["stale_after"].hex(), stale.hex())

    def test_settings_adjustment_uses_the_exact_draft_not_its_display_precision(self):
        poll = 1.2345678901234567
        self.app.config["poll_interval"] = poll
        self.app._open_settings()
        self.key("right")
        self.assertEqual(float(self.app.settings_draft["poll_interval"]).hex(), (poll + .25).hex())
        canvas = Canvas(40, 10)
        self.app._draw_settings(canvas, 40, 10)
        self.assertIn("…", screen(canvas))
        self.key("ctrl+a")
        self.type("1.2345678901234567")
        canvas = Canvas(40, 10)
        self.app._draw_settings(canvas, 40, 10)
        self.assertIn("…78901234567", screen(canvas))


if __name__ == "__main__":
    unittest.main()
