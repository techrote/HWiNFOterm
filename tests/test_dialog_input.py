"""Queries stay exact and dialog corrections stay visible at minimum size."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.queries import MAX_QUERY_LENGTH
from hwinfo_term.terminal import Event, cell_width
from hwinfo_term.tui import TUIApp


class DialogInputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        config = deepcopy(DEFAULT_CONFIG)
        config.update(cards_keys=[], cards_initialized=True, history_initialized=True)
        self.app = TUIApp(self.path, config, demo=True)
        template = demo_snapshot(1).readings["demo:cpu_temp"]
        self.first, self.wanted = "x" * 127 + "A", "x" * 127 + "B"
        self.app.store.ingest(Snapshot(1, {
            self.first: replace(template, key=self.first, label="Alpha"),
            self.wanted: replace(template, key=self.wanted, label="Beta"),
        }))
        self.app.selected_sensor = self.wanted

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def paste(self, value):
        self.app._handle_event(Event("paste", text=value))

    def draw(self, width=40, height=10):
        with redirect_stdout(io.StringIO()):
            self.app._render_frame(width, height, *self.app.store.snapshot())
        return ["".join(cell.char for cell in row) for row in self.app.previous_frame]

    def test_full_imported_key_assigns_requested_card_instead_of_shared_prefix(self):
        self.app.view = "cards"
        self.app._open_cards_editor(None)
        query = "key:" + self.wanted
        self.paste(query)
        self.assertEqual(self.app.overlay_query, query)
        self.assertEqual([row.reading.key for row in self.app._card_candidates(self.app.store.snapshot()[0])], [self.wanted])
        rows = self.draw()
        self.assertIn("…" + "x" * 28 + "B", rows[4])
        self.assertIn("Beta", rows[5])
        self.assertNotIn("Alpha", "\n".join(rows))
        self.key("enter")
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.config["cards_keys"], [self.wanted])
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved["cards_keys"], [self.wanted])

    def test_typed_long_filter_roundtrips_without_changing_its_match(self):
        self.app._dispatch("sensor.filter")
        query = 'key:"' + self.wanted + '"'
        for character in query:
            self.app._handle_event(Event("text", text=character))
        self.key("enter")
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved["filter_text"], query)
        restored = TUIApp(self.path, saved, demo=True)
        self.assertEqual([row.reading.key for row in restored._ordered_records(self.app.store.snapshot()[0])], [self.wanted])
        self.app._dispatch("sensor.filter")
        self.assertEqual(self.app.overlay_query, query)
        self.key("escape")
        self.assertEqual(self.app.filter_text, query)

    def test_query_limit_rejects_whole_insertion_and_keeps_existing_selection(self):
        for overlay, limit in (("filter", MAX_QUERY_LENGTH), ("cards_edit", MAX_QUERY_LENGTH), ("palette", 128)):
            with self.subTest(overlay=overlay):
                self.app.overlay = overlay
                self.app.overlay_query = "a" * (limit - 1)
                self.paste("x")
                self.assertEqual(len(self.app.overlay_query), limit)
                before = self.app.overlay_query
                self.app.overlay_index = self.app.cards_candidate_index = 3
                self.paste("key:" + self.wanted)
                self.assertEqual(self.app.overlay_query, before)
                self.assertEqual((self.app.overlay_index, self.app.cards_candidate_index), (3, 3))
                self.assertIn(f"Paste not inserted: limit {limit} chars", self.draw()[-1])
                self.app._handle_event(Event("text", text="z"))
                self.assertEqual(self.app.overlay_query, before)
                self.assertIn(f"Search limit: {limit} characters", self.draw()[-1])
                self.key("ctrl+a")
                self.assertEqual(self.app.overlay_query, "")

    def test_search_tail_keeps_unicode_clusters_and_final_disambiguating_character(self):
        for overlay in ("filter", "cards_edit", "palette"):
            self.app.overlay = overlay
            self.app.overlay_query = "prefix" * 12 + "e\u0301温度B"
            for hidden in (False, True):
                self.app.config["chrome_hidden"] = hidden
                rows = self.draw()
                self.assertTrue(any("e\u0301温度B" in row for row in rows))
                self.assertTrue(any("…" in row for row in rows))
                self.assertTrue(all(sum(cell_width(char) for char in row) == 40 for row in rows))
        self.assertEqual(self.app._search_tail("abcdefe\u0301Z", 2), "…Z")
        self.app.ascii_only = True
        self.assertTrue(self.app._search_tail("long" * 20 + "B", 10).startswith("<"))

    def test_settings_validation_feedback_survives_modal_border_and_hidden_header(self):
        for width, height in ((40, 10), (100, 30)):
            for hidden in (False, True):
                with self.subTest(size=(width, height), hidden=hidden):
                    self.app.config["chrome_hidden"] = hidden
                    self.key("f3")
                    self.app.settings_draft["stale_after"] = "inf"
                    self.key("enter")
                    rows = self.draw(width, height)
                    self.assertEqual(self.app.settings_index, 1)
                    self.assertIn("Stale timeout must be from 1 to 120", rows[-1])
                    self.assertTrue("DEMO" in rows[0] or "SIMULATED" in rows[0])
                    self.assertEqual(self.app.store.stale_after, 5.0)
                    self.key("ctrl+a")
                    self.paste("10")
                    self.key("enter")
                    self.assertIsNone(self.app.overlay)
                    self.assertEqual(self.app.store.stale_after, 10.0)
                    self.app.store.set_limits(self.app.store.history_seconds, 5.0)

    def test_watch_validation_focuses_offending_field_and_keeps_watch_unsaved(self):
        self.app._open_watch_form()
        for fields, index, message in ((["nan", "50", "0"], 0, "Trigger must be a finite number"),
                                        (["80", "bad", "0"], 1, "Rearm must be a finite number"),
                                        (["80", "50", "-1"], 2, "Duration must be 0–3600 seconds"),
                                        (["40", "50", "0"], 0, "Above watch: trigger ≥ rearm")):
            with self.subTest(fields=fields):
                self.app.watch_form["fields"] = fields
                self.key("ctrl+s")
                self.assertEqual(self.app.watch_form_field, index)
                self.assertEqual(self.app.overlay, "watch_form")
                self.assertIn(message, self.draw()[-1])
                self.assertEqual(self.app.config["watches"], [])
        self.app.watch_form["fields"] = ["80", "50", "0"]
        self.key("ctrl+s")
        self.assertIsNone(self.app.overlay)
        self.assertEqual(len(self.app.config["watches"]), 1)

    def test_persistent_save_failure_and_context_hint_remain_visible_with_dialog(self):
        with patch("hwinfo_term.tui.save_config", side_effect=OSError("disk full")):
            self.assertFalse(self.app._save())
        self.app.status_deadline = 0
        self.key("f3")
        for hidden in (False, True):
            self.app.config["chrome_hidden"] = hidden
            self.assertIn("Could not save settings", self.draw()[-1])
        self.assertTrue(self.app._save())
        self.app.status_deadline = 0
        self.assertIn("Ctrl+A clear", self.draw()[-1])

    def test_card_remove_button_does_not_overwrite_assignment_hint(self):
        self.app.config["cards_keys"] = [self.first]
        self.app._open_cards_editor(0)
        rows = self.draw()
        self.assertIn("Enter assign", rows[7])
        self.assertIn("[Remove card]", rows[7])
        hit = next(hit for hit in self.app.hits if hit.action == "cards_remove")
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))
        self.assertEqual(self.app.config["cards_keys"], [])


if __name__ == "__main__":
    unittest.main()
