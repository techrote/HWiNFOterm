"""A resize handle is still safe when the pointer does not move."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class PointerResizeTests(unittest.TestCase):
    def app(self, view, *, saved_rows=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        config = deepcopy(DEFAULT_CONFIG)
        keys = list(demo_snapshot(1).readings)
        config.update(history_keys=keys, cards_keys=keys, cards_initialized=True, history_initialized=True)
        if saved_rows is not None:
            config["history_chart_rows"] = {key: saved_rows for key in keys}
        app = TUIApp(Path(temporary.name), config, demo=True)
        app._save = Mock(return_value=True)
        app.store.ingest(demo_snapshot(1))
        app.view = view
        with redirect_stdout(io.StringIO()):
            app._render_frame(120, 40, *app.store.snapshot())
        hit = next(hit for hit in app.hits if hit.action == "recent_card_resize")
        return app, hit

    def press(self, app, hit):
        app._handle_event(Event("mouse", x=hit.x, y=hit.y, button=0, action="press"))
        self.assertEqual(app.drag["axis"], "recent_card")

    def test_plain_resize_click_without_override_preserves_implicit_height(self):
        for view in ("cards", "recent"):
            with self.subTest(view=view):
                app, hit = self.app(view)
                before = deepcopy(app.config["history_chart_rows"])
                rows = app._history_chart_rows(hit.payload)
                self.press(app, hit)
                app._handle_event(Event("mouse", x=hit.x, y=hit.y, button=0, action="release"))
                self.assertIsNone(app.drag)
                self.assertEqual(app.config["history_chart_rows"], before)
                self.assertEqual(app._history_chart_rows(hit.payload), rows)
                self.assertIn(f"{rows} rows", app.status_message)

    def test_plain_resize_click_with_saved_override_keeps_it(self):
        for view in ("cards", "recent"):
            with self.subTest(view=view):
                app, hit = self.app(view, saved_rows=5)
                before = deepcopy(app.config["history_chart_rows"])
                self.press(app, hit)
                app._handle_event(Event("mouse", x=hit.x, y=hit.y, button=0, action="release"))
                self.assertIsNone(app.drag)
                self.assertEqual(app.config["history_chart_rows"], before)
                self.assertIn("5 rows", app.status_message)

    def test_cancelled_resize_restores_present_or_absent_override(self):
        for view in ("cards", "recent"):
            for saved in (None, 5):
                for cancel in (Event("key", key="escape"), Event("focus", action="out")):
                    with self.subTest(view=view, saved=saved, cancel=cancel.kind):
                        app, hit = self.app(view, saved_rows=saved)
                        before = deepcopy(app.config["history_chart_rows"])
                        self.press(app, hit)
                        app._handle_event(Event("mouse", x=hit.x, y=hit.y + 1, button=0, action="move"))
                        self.assertNotEqual(app.config["history_chart_rows"], before)
                        app._handle_event(cancel)
                        self.assertIsNone(app.drag)
                        self.assertEqual(app.config["history_chart_rows"], before)

    def test_sibling_resize_handles_accept_a_click_without_creating_overrides(self):
        for view, actions in (("cards", ("cards_column_resize", "recent_chart_split")),
                              ("recent", ("recent_column_resize", "recent_chart_split")),
                              ("dashboard", ("column_divider", "row_divider"))):
            app, _ = self.app("cards")
            app.view = view
            with redirect_stdout(io.StringIO()):
                app._render_frame(120, 40, *app.store.snapshot())
            for action in actions:
                with self.subTest(view=view, action=action):
                    hit = next(hit for hit in app.hits if hit.action == action)
                    before = deepcopy(app.config)
                    app._handle_event(Event("mouse", x=hit.x, y=hit.y, button=0, action="press"))
                    self.assertIsNotNone(app.drag)
                    app._handle_event(Event("mouse", x=hit.x, y=hit.y, button=0, action="release"))
                    self.assertIsNone(app.drag)
                    self.assertEqual(app.config, before)


if __name__ == "__main__":
    unittest.main()
