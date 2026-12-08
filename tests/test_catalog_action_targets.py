"""Catalog actions never reuse a reading excluded by current source/filter state."""

import io
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class CatalogActionTargetTests(unittest.TestCase):
    ACTIONS = ('p', 'w', 'insert', 'enter', 'delete')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.reading = demo_snapshot(1).readings['demo:cpu_temp']

    def app(self, view='sensors', hidden=False, readings=None):
        config = deepcopy(DEFAULT_CONFIG)
        config.update(chrome_hidden=hidden, history_initialized=True, cards_initialized=True)
        app = TUIApp(self.directory, config, demo=True)
        app._save = Mock()
        app.store.ingest(Snapshot(1, readings or {self.reading.key: self.reading}))
        app.view = view
        app.focused_tile = 'sensors'
        app.selected_sensor = self.reading.key
        return app

    def event(self, app, command):
        app._handle_event(Event('text', text=command) if command in {'p', 'w', 'k', 'l', 'o'}
                          else Event('key', key=command))

    def draw(self, app, size=(40, 10)):
        with redirect_stdout(io.StringIO()):
            app._render_frame(*size, *app.store.snapshot())
        return '\n'.join(''.join(cell.char for cell in row) for row in app.previous_frame)

    def invalidate(self, app, kind):
        if kind == 'quality':
            app.config['sensor_quality'] = 'available'
            app._catalog_changed()
            app.store.source_error('provider disconnected')
        elif kind == 'query':
            app.filter_text = 'label:package'
            app._catalog_changed()
            changed = replace(self.reading, label='Board Temperature')
            app.store.ingest(Snapshot(2, {changed.key: changed}))
        else:
            app.config['sensor_kind'] = 'temperature'
            app._catalog_changed()
            changed = replace(self.reading, kind='fan', unit='RPM')
            app.store.ingest(Snapshot(2, {changed.key: changed}))

    def assert_no_action(self, app, command, view, size=(40, 10)):
        before = deepcopy({key: app.config[key] for key in ('pinned', 'history_keys', 'watches')})
        self.event(app, command)
        self.assertEqual(app.view, view)
        self.assertIsNone(app.overlay)
        self.assertEqual({key: app.config[key] for key in before}, before)
        self.assertIsNone(app.selected_sensor)
        if command != 'delete':
            self.assertIn('No selection', app.status_message)
            self.assertIn('No selection', self.draw(app, size))

    def test_manual_empty_query_type_and_quality_filters_have_no_action_target(self):
        for view in ('sensors', 'dashboard'):
            for filter_kind in ('query', 'type', 'quality'):
                for command in self.ACTIONS:
                    with self.subTest(view=view, filter=filter_kind, command=command):
                        extra = replace(self.reading, key='fan', kind='fan', unit='RPM', label='Fan')
                        app = self.app(view, readings={self.reading.key: self.reading, extra.key: extra})
                        if filter_kind == 'query':
                            app._handle_event(Event('text', text='/'))
                            app._handle_event(Event('paste', text='not-present'))
                            self.event(app, 'enter')
                        elif filter_kind == 'type':
                            app.filter_text = f'key:{self.reading.key}'
                            self.event(app, 'k')
                        else:
                            self.event(app, 'l')
                            self.event(app, 'l')
                        self.draw(app)
                        self.assertFalse([hit for hit in app.hits if hit.action == 'sensor_select'])
                        self.assert_no_action(app, command, view)

    def test_source_updates_clear_empty_focused_catalog_selection_before_actions(self):
        for view in ('sensors', 'dashboard'):
            for size in ((40, 10), (120, 30)):
                for hidden in (False, True):
                    for filter_kind in ('quality', 'query', 'type'):
                        for command in self.ACTIONS:
                            with self.subTest(view=view, size=size, hidden=hidden, filter=filter_kind, command=command):
                                app = self.app(view, hidden)
                                self.invalidate(app, filter_kind)
                                self.draw(app, size)
                                self.assertFalse([hit for hit in app.hits if hit.action == 'sensor_select'])
                                self.assertIsNone(app.selected_sensor)
                                self.assert_no_action(app, command, view, size)

    def test_source_updates_are_checked_again_at_the_action_boundary(self):
        for view in ('sensors', 'dashboard'):
            for filter_kind in ('quality', 'query', 'type'):
                for command in self.ACTIONS[:-1]:
                    with self.subTest(view=view, filter=filter_kind, command=command):
                        app = self.app(view)
                        self.draw(app)
                        self.invalidate(app, filter_kind)
                        self.assertEqual(app.selected_sensor, self.reading.key)
                        self.assert_no_action(app, command, view)

    def test_redraw_reselects_a_matching_row_without_changing_an_action_target_in_flight(self):
        other = replace(self.reading, key='other', label='Other Package')
        app = self.app(readings={self.reading.key: self.reading, other.key: other})
        app.config['sensor_kind'] = 'temperature'
        self.draw(app)
        app.store.ingest(Snapshot(2, {self.reading.key: replace(self.reading, kind='fan'), other.key: other}))
        self.event(app, 'p')
        self.assertEqual(app.config['pinned'], [])
        self.assertIsNone(app.selected_sensor)
        self.assertIn('No selection', app.status_message)
        self.draw(app)
        self.assertEqual(app.selected_sensor, other.key)
        self.assertIn(other.key, [hit.payload for hit in app.hits if hit.action == 'sensor_select'])
        self.event(app, 'p')
        self.assertEqual(app.config['pinned'], [other.key])

    def test_palette_actions_apply_the_same_current_catalog_membership_rule(self):
        for command in ('sensor.pin_toggle', 'metrics.remove_selected', 'history.track_selected', 'watch.add'):
            with self.subTest(command=command):
                app = self.app()
                app.config['pinned'] = [self.reading.key]
                self.draw(app)
                self.invalidate(app, 'quality')
                app.overlay = 'palette'
                app._dispatch(command)
                self.assertIsNone(app.overlay)
                self.assertIsNone(app.selected_sensor)
                self.assertEqual(app.config['pinned'], [self.reading.key])
                self.assertEqual(app.config['history_keys'], [])
                self.assertIn('No selection', app.status_message)

    def test_unpinning_last_pinned_only_row_cannot_repin_the_excluded_selection(self):
        app = self.app()
        app.config.update(pinned=[self.reading.key], sensor_pinned_only=True)
        self.draw(app)
        self.event(app, 'p')
        self.assertEqual(app.config['pinned'], [])
        self.assert_no_action(app, 'p', 'sensors')
        app._dispatch('sensor.filter_clear')
        self.event(app, 'p')
        self.assertEqual(app.config['pinned'], [self.reading.key])

    def test_mouse_wheel_keeps_deliberate_matching_selection_for_actions(self):
        readings = {self.reading.key: self.reading}
        readings.update({f'fixture:{index:02}': replace(self.reading, key=f'fixture:{index:02}', label=f'Other {index:02}')
                         for index in range(20)})
        for view in ('sensors', 'dashboard'):
            for command in self.ACTIONS:
                with self.subTest(view=view, command=command):
                    app = self.app(view, readings=readings)
                    if view == 'dashboard':
                        app.maximized_tile = 'sensors'
                    self.draw(app)
                    app._handle_event(Event('mouse', action='wheel', wheel=-1, x=5, y=6))
                    self.draw(app)
                    self.assertEqual(app.selected_sensor, self.reading.key)
                    self.assertNotIn(self.reading.key, [hit.payload for hit in app.hits if hit.action == 'sensor_select'])
                    self.event(app, command)
                    self.assertEqual(app.selected_sensor, self.reading.key)
                    if command == 'p':
                        self.assertEqual(app.config['pinned'], [self.reading.key])
                    elif command == 'w':
                        self.assertEqual(app.watch_form['sensor'], self.reading.key)
                    elif command == 'insert':
                        self.assertEqual(app.config['history_keys'], [self.reading.key])
                    elif command == 'enter':
                        self.assertEqual(app.view, 'history')
                    else:
                        self.assertEqual(app.config['pinned'], [])
                        self.assertEqual(app.config['history_keys'], [])

    def test_stale_pointer_rows_cannot_select_or_complete_a_pre_outage_double_click(self):
        for view in ('sensors', 'dashboard'):
            for first_click_before_outage in (False, True):
                with self.subTest(view=view, first_click_before_outage=first_click_before_outage):
                    app = self.app(view)
                    app.config['sensor_quality'] = 'available'
                    self.draw(app)
                    hit = next(hit for hit in app.hits if hit.action == 'sensor_select')
                    click = Event('mouse', action='press', button=0, x=hit.x, y=hit.y)
                    with patch('hwinfo_term.tui.time.monotonic', return_value=time.monotonic()):
                        if first_click_before_outage:
                            app._handle_event(click)
                        app.store.source_error('provider disconnected before click')
                        app._handle_event(click)
                        self.assertIsNone(app.last_click)
                        self.assertIsNone(app.selected_sensor)
                        self.assertEqual(app.config['pinned'], [])
                        self.assertIn('No selection', app.status_message)
                        app.store.ingest(Snapshot(2, {self.reading.key: self.reading}))
                        self.draw(app)
                        app._handle_event(click)
                        self.assertEqual(app.config['pinned'], [], 'the recovery click must begin a new gesture')
                        self.assertEqual(app.selected_sensor, self.reading.key)
                        app._handle_event(click)
                        self.assertEqual(app.config['pinned'], [self.reading.key])

    def test_global_history_navigation_is_available_without_a_catalog_selection(self):
        for use_keyboard in (False, True):
            with self.subTest(use_keyboard=use_keyboard):
                app = self.app()
                self.invalidate(app, 'quality')
                self.draw(app)
                self.assertIsNone(app.selected_sensor)
                if use_keyboard:
                    app._handle_event(Event('text', text='3'))
                else:
                    hit = next(hit for hit in app.hits if hit.action == 'command' and hit.payload == 'view.history')
                    app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))
                self.assertEqual(app.view, 'history')

    def test_catalog_rendering_and_filters_do_not_replace_other_collection_selections(self):
        for view in ('dashboard', 'cards', 'recent'):
            with self.subTest(view=view):
                app = self.app(view)
                missing = 'assigned:missing'
                app.config.update(pinned=[missing], cards_keys=[missing], history_keys=[missing])
                app.selected_sensor = missing
                app.cards_selected_index = 0
                app.focused_tile = 'metrics'
                app.filter_text = 'no-matches'
                self.draw(app, (120, 30))
                self.assertEqual(app.selected_sensor, missing)
                if view == 'dashboard':
                    self.event(app, 'p')
                    self.assertEqual(app.config['pinned'], [])
                else:
                    self.event(app, 'enter')
                    if view == 'cards':
                        self.assertEqual((app.overlay, app.cards_edit_index), ('cards_edit', 0))
                    else:
                        self.assertEqual((app.view, app.selected_sensor), ('history', missing))


if __name__ == '__main__':
    unittest.main()
