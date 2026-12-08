"""Bounded fields reject whole insertions instead of saving a silent prefix."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Event, cell_width
from hwinfo_term.tui import MAX_GROUP_NAME_LENGTH, MAX_NUMERIC_DRAFT_LENGTH, TUIApp


class BoundedEditorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)
        self.app.store.ingest(demo_snapshot(1))
        self.app.selected_sensor = 'demo:cpu_temp'

    def key(self, key):
        self.app._handle_event(Event('key', key=key))

    def type(self, text):
        for character in text:
            self.app._handle_event(Event('text', text=character))

    def paste(self, text):
        self.app._handle_event(Event('paste', text=text))

    def draw(self):
        with redirect_stdout(io.StringIO()):
            self.app._render_frame(40, 10, *self.app.store.snapshot())
        return [''.join(cell.char for cell in row) for row in self.app.previous_frame]

    def test_typed_25_digit_threshold_keeps_its_value_and_visible_suffix(self):
        requested = '1' + '0' * 23 + '7'
        self.app._open_watch_form()
        self.key('ctrl+a')
        self.type(requested)
        self.assertEqual(self.app.watch_form['fields'][0], requested)
        self.assertIn('…' + requested[-23:], self.draw()[4])
        self.key('ctrl+s')
        self.assertIsNone(self.app.overlay)
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved['watches'][0]['above'].hex(), float(requested).hex())
        self.assertNotEqual(saved['watches'][0]['above'], float(requested[:24]))

    def test_long_valid_setting_stays_literal_until_save(self):
        requested = '0.' + '0' * 24 + '75e24'
        self.key('f3')
        self.type(requested)
        self.assertEqual(self.app.settings_draft['poll_interval'], requested)
        self.assertIn('…', '\n'.join(self.draw()))
        self.assertIn('75e24', '\n'.join(self.draw()))
        self.key('enter')
        self.assertIsNone(self.app.overlay)
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved['poll_interval'], .75)

    def test_numeric_bound_rejects_whole_typed_chunk_and_paste(self):
        for overlay in ('settings', 'watch_form'):
            with self.subTest(overlay=overlay):
                self.app.overlay = None
                if overlay == 'settings':
                    self.app._open_settings()
                else:
                    self.app._open_watch_form()
                self.key('ctrl+a')
                requested = '0' * (MAX_NUMERIC_DRAFT_LENGTH - 1) + '1'
                self.type(requested)
                read = lambda: (self.app.settings_draft['poll_interval'] if overlay == 'settings'
                                else self.app.watch_form['fields'][0])
                self.assertEqual(read(), requested)
                self.app._handle_event(Event('text', text='23'))
                self.assertEqual(read(), requested)
                self.assertIn(f'Numeric limit: {MAX_NUMERIC_DRAFT_LENGTH} characters', self.draw()[-1])
                self.paste('1' * (MAX_NUMERIC_DRAFT_LENGTH + 1))
                self.assertEqual(read(), requested)
                self.assertIn(f'Paste not inserted: limit {MAX_NUMERIC_DRAFT_LENGTH} chars', self.draw()[-1])

    def test_long_numeric_paste_normalizes_only_after_complete_finite_validation(self):
        self.app._open_watch_form()
        requested = '1' + '0' * 24
        self.paste(requested)
        expected = self.app.watch_form['fields'][0]
        self.assertEqual(float(expected).hex(), float(requested).hex())
        self.assertLessEqual(len(expected), 24)
        for invalid in ('1e1000', 'nan', 'inf', '1e--3'):
            self.paste(invalid)
            self.assertEqual(self.app.watch_form['fields'][0], expected)
            self.assertEqual(self.app.overlay, 'watch_form')

    def test_oversized_group_paste_does_not_create_or_rename_a_prefix(self):
        original = 'Original group'
        self.app.config.update(history_groups=[{'name': original, 'metrics': []}], active_history_group=original)
        for mode in ('new', 'rename'):
            with self.subTest(mode=mode):
                self.app._open_history_group_name(mode)
                before = self.app.overlay_query
                self.paste('X' * (MAX_GROUP_NAME_LENGTH + 1))
                self.assertEqual(self.app.overlay_query, before)
                self.assertIn('Paste not inserted: limit 32 chars', self.draw()[-1])
                self.assertEqual(self.app.config['history_groups'], [{'name': original, 'metrics': []}])

    def test_full_unicode_group_name_stays_visible_at_its_end_and_roundtrips(self):
        requested = '界' * (MAX_GROUP_NAME_LENGTH - 1) + 'A'
        self.app._open_history_group_name('new')
        self.paste(requested)
        self.assertEqual(self.app.overlay_query, requested)
        rows = self.draw()
        self.assertIn('…', rows[5])
        self.assertIn('界A', rows[5])
        self.assertTrue(all(sum(cell_width(char) for char in row) == 40 for row in rows))
        self.type('B')
        self.assertEqual(self.app.overlay_query, requested)
        self.assertIn('Name limit: 32 characters', self.draw()[-1])
        self.key('enter')
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved['history_groups'][0]['name'], requested)

    def test_group_save_defensively_rejects_an_oversized_draft(self):
        self.app._open_history_group_name('new')
        self.app.overlay_query = 'Z' * (MAX_GROUP_NAME_LENGTH + 1)
        self.key('enter')
        self.assertEqual(self.app.overlay, 'history_group_name')
        self.assertEqual(self.app.config['history_groups'], [])
        self.assertIn('Name limit: 32 characters', self.draw()[-1])


if __name__ == '__main__':
    unittest.main()
