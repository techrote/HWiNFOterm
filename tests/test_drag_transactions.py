"""Resize previews commit on release and survive unrelated saves correctly."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


GEOMETRIES = (
    ('cards', 'recent_card_resize', 'history_chart_rows', 'vertical'),
    ('recent', 'recent_card_resize', 'history_chart_rows', 'vertical'),
    ('cards', 'recent_chart_split', 'history_stats_widths', 'horizontal'),
    ('cards', 'cards_column_resize', 'cards_column_widths', 'horizontal'),
    ('recent', 'recent_column_resize', 'history_column_widths', 'horizontal'),
    ('dashboard', 'column_divider', 'column_ratio', 'horizontal'),
    ('dashboard', 'row_divider', 'row_ratio', 'vertical'),
)


class DragTransactionTests(unittest.TestCase):
    def app(self, view):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        config = deepcopy(DEFAULT_CONFIG)
        snapshot = demo_snapshot(1)
        keys = list(snapshot.readings)
        config.update(cards_keys=keys, cards_initialized=True, history_keys=keys, history_initialized=True)
        app = TUIApp(Path(temporary.name), config, demo=True)
        app.store.ingest(snapshot)
        app.view = view
        self.draw(app)
        self.assertTrue(app._save())
        return app

    def draw(self, app, width=120, height=40):
        with redirect_stdout(io.StringIO()):
            app._render_frame(width, height, *app.store.snapshot())

    def preview(self, geometry):
        view, action, field, direction = geometry
        app = self.app(view)
        hit = next(hit for hit in app.hits if hit.action == action)
        before = deepcopy(app.config[field])
        app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))
        point = (hit.x + (4 if direction == 'horizontal' else 0), hit.y + (2 if direction == 'vertical' else 0))
        with patch('hwinfo_term.tui.shutil.get_terminal_size', return_value=(120, 40)):
            app._handle_event(Event('mouse', action='move', button=0, x=point[0], y=point[1]))
        current = getattr(app, field) if field in {'column_ratio', 'row_ratio'} else app.config[field]
        self.assertNotEqual(current, before)
        return app, field, before, deepcopy(current), point

    def test_background_save_preserves_unfinished_geometry_but_keeps_new_event(self):
        for geometry in GEOMETRIES:
            with self.subTest(geometry=geometry):
                app, field, before, preview, point = self.preview(geometry)
                app.config['events'].insert(0, {'time': '2026-12-08T00:00:00+00:00', 'watch': 'fixture',
                                                'sensor': 'demo:cpu_temp', 'label': 'Synthetic event',
                                                'state': 'triggered', 'value': 90.0})
                self.assertTrue(app._save())
                saved, error = load_config(app.state_dir)
                self.assertIsNone(error)
                self.assertEqual(saved[field], before)
                self.assertEqual(saved['events'][0]['label'], 'Synthetic event')
                self.assertIsNotNone(app.drag)
                self.assertEqual(app.config[field], preview)
                app._handle_event(Event('mouse', action='release', button=0, x=point[0], y=point[1]))
                self.assertIsNone(app.drag)
                saved, error = load_config(app.state_dir)
                self.assertIsNone(error)
                self.assertEqual(saved[field], preview)
                self.assertEqual(len(saved['events']), 1)

    def test_focus_cancel_after_background_save_leaves_no_preview_on_disk(self):
        for geometry in GEOMETRIES:
            with self.subTest(geometry=geometry):
                app, field, before, _, _ = self.preview(geometry)
                self.assertTrue(app._save())
                app._handle_event(Event('focus', action='out'))
                self.assertIsNone(app.drag)
                self.assertEqual(app.config[field], before)
                saved, _ = load_config(app.state_dir)
                self.assertEqual(saved[field], before)

    def test_keyboard_dialog_chrome_and_new_pointer_gestures_cancel_preview(self):
        interruptions = (Event('key', key='f3'), Event('key', key='ctrl+p'), Event('key', key='f2'),
                         Event('text', text='2'), Event('key', key='home'), Event('paste', text='q'),
                         Event('mouse', action='wheel', wheel=-1), Event('mouse', action='press', button=0, x=0, y=39),
                         Event('mouse', action='press', button=2, x=0, y=39))
        for event in interruptions:
            with self.subTest(event=event):
                app, field, before, _, point = self.preview(GEOMETRIES[0])
                app._handle_event(event)
                self.assertIsNone(app.drag)
                self.assertEqual(app.config[field], before)
                app._handle_event(Event('mouse', action='move', button=0, x=point[0], y=point[1] + 2))
                app._handle_event(Event('mouse', action='release', button=0, x=point[0], y=point[1] + 2))
                self.assertEqual(app.config[field], before)
                saved, _ = load_config(app.state_dir)
                self.assertEqual(saved[field], before)

    def test_escape_cancels_only_drag_and_does_not_restore_maximized_tile(self):
        app, field, before, _, _ = self.preview(GEOMETRIES[0])
        app.maximized_tile = 'metrics'
        app._handle_event(Event('key', key='escape'))
        self.assertIsNone(app.drag)
        self.assertEqual(app.config[field], before)
        self.assertEqual(app.maximized_tile, 'metrics')

    def test_direct_view_command_and_terminal_resize_cancel_old_coordinates(self):
        for resize in (None, (40, 10), (39, 9), (160, 60)):
            with self.subTest(resize=resize):
                app, field, before, _, point = self.preview(GEOMETRIES[0])
                if resize is None:
                    app._dispatch('view.source')
                else:
                    self.draw(app, *resize)
                self.assertIsNone(app.drag)
                self.assertEqual(app.config[field], before)
                app._handle_event(Event('mouse', action='release', button=0, x=point[0], y=point[1]))
                saved, _ = load_config(app.state_dir)
                self.assertEqual(saved[field], before)

    def test_shutdown_cancels_unfinished_drag_before_final_save(self):
        for ending in ('eof', 'ctrl+c', 'interrupt'):
            with self.subTest(ending=ending):
                app, field, before, _, _ = self.preview(GEOMETRIES[0])
                app.reader = Mock()
                terminal = Mock()
                terminal.__enter__ = Mock(return_value=terminal)
                terminal.__exit__ = Mock(return_value=False)
                if ending == 'interrupt':
                    terminal.next_event.side_effect = KeyboardInterrupt
                else:
                    terminal.next_event.return_value = Event('eof') if ending == 'eof' else Event('key', key=ending)
                with patch('hwinfo_term.tui.TerminalSession', return_value=terminal), \
                        patch('hwinfo_term.tui.shutil.get_terminal_size', return_value=(120, 40)), redirect_stdout(io.StringIO()):
                    self.assertEqual(app.run(), 0)
                self.assertIsNone(app.drag)
                saved, _ = load_config(app.state_dir)
                self.assertEqual(saved[field], before)
                app.reader.stop.assert_called_once()

    def test_focus_boundary_starts_a_new_pin_double_click_sequence(self):
        app = self.app('sensors')
        hit = next(hit for hit in app.hits if hit.action == 'sensor_select')
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.0):
            app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))
        self.assertNotIn(hit.payload, app.config['pinned'])
        app._handle_event(Event('focus', action='out'))
        app._handle_event(Event('focus', action='in'))
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.2):
            app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))
        self.assertNotIn(hit.payload, app.config['pinned'])
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.3):
            app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))
        self.assertIn(hit.payload, app.config['pinned'])

    def test_focus_boundary_starts_a_new_card_removal_double_click_sequence(self):
        app = self.app('cards')
        hit = next(hit for hit in app.hits if hit.action == 'cards_card')
        before = app.config['cards_keys'].copy()
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.0):
            app._handle_event(Event('mouse', action='press', button=2, x=hit.x, y=hit.y))
        app._handle_event(Event('focus', action='out'))
        app._handle_event(Event('focus', action='in'))
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.2):
            app._handle_event(Event('mouse', action='press', button=2, x=hit.x, y=hit.y))
        self.assertEqual(app.config['cards_keys'], before)
        with patch('hwinfo_term.tui.time.monotonic', return_value=100.3):
            app._handle_event(Event('mouse', action='press', button=2, x=hit.x, y=hit.y))
        self.assertEqual(len(app.config['cards_keys']), len(before) - 1)


if __name__ == '__main__':
    unittest.main()
