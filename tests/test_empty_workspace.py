"""Empty compact workspaces retain obvious keyboard and pointer next steps."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class EmptyWorkspaceTests(unittest.TestCase):
    def app(self, mode='demo', hidden=True):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        state = Path(directory.name)
        config = deepcopy(DEFAULT_CONFIG)
        config.update(cards_keys=[], history_keys=[], cards_initialized=True, history_initialized=True, chrome_hidden=hidden)
        kwargs = {'replay_path': state / 'fixture.jsonl'} if mode == 'replay' else {'demo': mode == 'demo'}
        app = TUIApp(state, config, **kwargs)
        app.store.ingest(demo_snapshot(1))
        return app

    def draw(self, app):
        with redirect_stdout(io.StringIO()):
            app._render_frame(40, 10, *app.store.snapshot())
        for hit in app.hits:
            self.assertTrue(0 <= hit.x and hit.x + hit.width <= 40 and 0 <= hit.y and hit.y + hit.height <= 10)
        return [''.join(cell.char for cell in row) for row in app.previous_frame]

    def click(self, app, command):
        hit = next(hit for hit in reversed(app.hits) if hit.action == 'command' and hit.payload == command)
        app._handle_event(Event('mouse', action='press', button=0, x=hit.x, y=hit.y))

    def test_empty_cards_offer_add_with_source_marker_in_every_mode(self):
        for mode in ('live', 'demo', 'replay'):
            for hidden in (False, True):
                with self.subTest(mode=mode, hidden=hidden):
                    app = self.app(mode, hidden)
                    app.view = 'cards'
                    rows = self.draw(app)
                    self.assertIn('[N Add card]', '\n'.join(rows))
                    self.assertIn('Search readings', '\n'.join(rows))
                    marker = 'REPLAY' if mode == 'replay' else ('DEMO' if hidden else 'SIMULATED DATA') if mode == 'demo' else 'SM2'
                    self.assertIn(marker, rows[0])
                    self.click(app, 'cards.add')
                    self.assertEqual(app.overlay, 'cards_edit')
                    self.assertTrue(app.cards_edit_append)
                    app._handle_event(Event('key', key='enter'))
                    self.assertEqual(len(app.config['cards_keys']), 1)

    def test_empty_recent_instructions_lead_to_a_tracked_reading_by_keyboard(self):
        for hidden in (False, True):
            with self.subTest(hidden=hidden):
                app = self.app(hidden=hidden)
                app.view = 'recent'
                text = '\n'.join(self.draw(app))
                self.assertIn('[2 Sensors]', text)
                self.assertIn('then Insert to track', text)
                self.click(app, 'view.sensors')
                self.assertEqual(app.view, 'sensors')
                app._handle_event(Event('key', key='down'))
                selected = app.selected_sensor
                app._handle_event(Event('key', key='insert'))
                self.assertEqual(app.config['history_keys'], [selected])
                app._handle_event(Event('text', text='7'))
                self.assertNotIn('No recent-history metrics', '\n'.join(self.draw(app)))
                saved, error = load_config(app.state_dir)
                self.assertIsNone(error)
                self.assertEqual(saved['history_keys'], [selected])

    def test_empty_named_group_offers_membership_editor_without_removing_history(self):
        app = self.app()
        app.config.update(history_keys=list(demo_snapshot(1).readings),
                          history_groups=[{'name': 'Cooling', 'metrics': []}], active_history_group='Cooling')
        before = app.config['history_keys'].copy()
        app.view = 'recent'
        text = '\n'.join(self.draw(app))
        self.assertIn('[G Add group metrics]', text)
        self.assertIn('Space toggles', text)
        self.click(app, 'history.group_manage')
        self.assertEqual(app.overlay, 'history_groups')
        app._handle_event(Event('text', text=' '))
        self.assertEqual(app.config['history_groups'][0]['metrics'], [before[0]])
        self.assertEqual(app.config['history_keys'], before)
        app._handle_event(Event('key', key='escape'))
        self.assertNotIn('This group has no metrics', '\n'.join(self.draw(app)))


if __name__ == '__main__':
    unittest.main()
