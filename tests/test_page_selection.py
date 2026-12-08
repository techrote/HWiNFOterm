"""Paging keeps keyboard actions on a visible reading across list/grid layouts."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class PageSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        config = deepcopy(DEFAULT_CONFIG)
        self.keys = [f'fixture:{index:02}' for index in range(40)]
        config.update(cards_keys=self.keys.copy(), history_keys=self.keys.copy(), pinned=self.keys[:32],
                      cards_initialized=True, history_initialized=True, cards_columns=3, history_columns=3,
                      history_chart_rows={key: (8 if index % 5 in {0, 1} else 1) for index, key in enumerate(self.keys)})
        self.app = TUIApp(Path(temporary.name), config, demo=True)
        self.app._save = Mock()
        reading = demo_snapshot(1).readings['demo:cpu_temp']
        self.app.store.ingest(Snapshot(1, {key: replace(reading, key=key, label=f'Metric {index:02}')
                                          for index, key in enumerate(self.keys) if index != 7}))
        self.app.selected_sensor = self.keys[0]
        self.app.cards_selected_index = 0

    def key(self, key):
        self.app._handle_event(Event('key', key=key))

    def draw(self, width=40, height=10):
        with redirect_stdout(io.StringIO()):
            self.app._render_frame(width, height, *self.app.store.snapshot())
        return [''.join(cell.char for cell in row) for row in self.app.previous_frame]

    def visible(self, action):
        return [hit.payload for hit in self.app.hits if hit.action == action]

    def test_minimum_sensor_page_moves_enter_and_insert_targets_with_the_row(self):
        self.app.view = 'sensors'
        self.app.config['history_keys'] = []
        self.draw()
        self.assertEqual(self.visible('sensor_select'), [self.keys[0]])
        self.key('pagedown')
        self.draw()
        self.assertEqual(self.visible('sensor_select'), [self.keys[1]])
        self.assertEqual(self.app.selected_sensor, self.keys[1])
        self.key('insert')
        self.assertEqual(self.app.config['history_keys'], [self.keys[1]])
        self.key('enter')
        self.assertEqual((self.app.view, self.app.selected_sensor), ('history', self.keys[1]))

    def test_compact_card_page_edits_the_visible_slot(self):
        self.app.view = 'cards'
        self.draw()
        self.key('pagedown')
        self.draw()
        self.assertEqual(self.visible('cards_card'), [1])
        self.assertEqual(self.app.cards_selected_index, 1)
        self.key('enter')
        self.assertEqual(self.app.cards_edit_index, 1)
        self.app._handle_event(Event('paste', text='key:fixture:39'))
        self.key('enter')
        self.assertEqual(self.app.config['cards_keys'][:3], [self.keys[0], self.keys[-1], self.keys[2]])

    def test_compact_recent_page_opens_visible_history_and_keeps_missing_slots(self):
        self.app.view = 'recent'
        self.draw()
        for _ in range(7):
            self.key('pagedown')
            self.draw()
        self.assertEqual(self.app.selected_sensor, self.keys[7])
        self.assertIn(self.keys[7], self.visible('recent_metric_select'))
        self.key('enter')
        self.assertEqual((self.app.view, self.app.selected_sensor), ('history', self.keys[7]))
        self.assertIn('MISSING', '\n'.join(self.draw()))

    def test_variable_grid_pages_cover_every_slot_in_both_directions(self):
        for view, action in (('cards', 'cards_card'), ('recent', 'recent_metric_select')):
            for hidden in (False, True):
                for size in ((40, 10), (100, 24), (160, 35)):
                    for direction in ('pagedown', 'pageup'):
                        with self.subTest(view=view, hidden=hidden, size=size, direction=direction):
                            self.app.view = view
                            self.app.config['chrome_hidden'] = hidden
                            self.key('home' if direction == 'pagedown' else 'end')
                            seen = set()
                            previous = None
                            for _ in range(len(self.keys) + 2):
                                self.draw(*size)
                                visible = self.visible(action)
                                selected = self.app.cards_selected_index if view == 'cards' else self.app.selected_sensor
                                self.assertIn(selected, visible)
                                seen.update(visible)
                                state = (self.app.tile_scroll[view], selected)
                                if state == previous:
                                    break
                                previous = state
                                self.key(direction)
                            self.assertEqual(seen, set(range(len(self.keys))) if view == 'cards' else set(self.keys))

    def test_wheel_browsing_is_independent_but_next_keyboard_page_has_a_visible_target(self):
        for view, action in (('sensors', 'sensor_select'), ('cards', 'cards_card'), ('recent', 'recent_metric_select')):
            with self.subTest(view=view):
                self.app.view = view
                self.key('home')
                self.draw()
                self.app._handle_event(Event('mouse', action='wheel', wheel=-1, x=5, y=6))
                self.draw()
                self.assertEqual(self.app.selected_sensor, self.keys[0])
                self.assertNotIn(0 if view == 'cards' else self.keys[0], self.visible(action))
                self.key('pagedown')
                self.draw()
                selected = self.app.cards_selected_index if view == 'cards' else self.app.selected_sensor
                self.assertIn(selected, self.visible(action))
                self.assertNotEqual(self.app.selected_sensor, self.keys[0])

    def test_focused_dashboard_pages_keep_metric_and_history_actions_visible(self):
        self.app.view = 'dashboard'
        self.app.focused_tile = 'metrics'
        self.draw()
        self.key('pagedown')
        self.draw()
        selected = self.app.selected_sensor
        self.assertEqual(self.app.focused_tile, 'metrics')
        self.assertIn(selected, self.visible('metric_select'))
        self.key('delete')
        self.assertNotIn(selected, self.app.config['pinned'])
        self.app.focused_tile = 'history'
        self.app.maximized_tile = 'history'
        self.key('home')
        for direction in ('pagedown', 'pageup'):
            self.key('home' if direction == 'pagedown' else 'end')
            seen, previous = set(), None
            for _ in range(len(self.keys) + 2):
                self.draw(100, 24)
                self.assertEqual(self.app.focused_tile, 'history')
                self.assertIn(self.app.selected_sensor, self.visible('history_select'))
                seen.update(self.visible('history_select'))
                state = (self.app.tile_scroll['history'], self.app.selected_sensor)
                if state == previous:
                    break
                previous = state
                self.key(direction)
            self.assertEqual(seen, set(self.keys))

    def test_watch_and_event_pages_edit_or_inspect_the_visible_selection(self):
        self.app.config['watches'] = [dict(id=str(i), sensor=self.keys[i], label=f'Watch {i}', above=90., below=80., duration=0.)
                                      for i in range(20)]
        self.app.config['events'] = [dict(watch=str(i), sensor=self.keys[i], label=f'Event {i}', state='triggered', value=90.)
                                     for i in range(20)]
        self.app.view = 'alerts'
        self.draw()
        self.key('pagedown')
        self.draw()
        self.assertIn(self.app.watch_index, self.visible('watch_select'))
        self.assertGreater(self.app.watch_index, 0)
        selected = self.app.watch_index
        self.key('enter')
        self.assertEqual(self.app.watch_form['edit_index'], selected)
        self.key('escape')
        self.key('tab')
        self.draw()
        self.key('pagedown')
        self.draw()
        self.assertIn(self.app.event_index, self.visible('event_open'))
        selected = self.app.config['events'][self.app.event_index]['sensor']
        self.key('enter')
        self.assertEqual(self.app.event_detail['sensor'], selected)


if __name__ == '__main__':
    unittest.main()
