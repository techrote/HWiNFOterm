"""Keyboard paging reaches complete catalogs and every narrow help line."""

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
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import COMMANDS, ShiftedCanvas, TUIApp


class DialogNavigationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        reading = demo_snapshot(1).readings['demo:cpu_temp']
        self.keys = [f'fixture:{index:03}' for index in range(100)]
        self.app.store.ingest(Snapshot(1, {
            key: replace(reading, key=key, label=f'Metric {index:03}')
            for index, key in enumerate(self.keys)
        }))

    def key(self, key):
        self.app._handle_event(Event('key', key=key))

    def draw(self, width=40, height=10):
        with redirect_stdout(io.StringIO()):
            self.app._render_frame(width, height, *self.app.store.snapshot())
        return [''.join(cell.char for cell in row) for row in self.app.previous_frame]

    def test_card_picker_pages_by_visible_rows_and_assigns_last_result(self):
        self.app.config.update(cards_keys=[], cards_initialized=True)
        self.app._open_cards_editor(None)
        self.draw()
        visible = [hit for hit in self.app.hits if hit.action == 'cards_candidate']
        self.assertEqual(len(visible), 2)
        self.key('pagedown')
        self.assertEqual(self.app.cards_candidate_index, len(visible))
        self.assertIn('Metric 002', '\n'.join(self.draw()))
        self.key('pageup')
        self.assertEqual(self.app.cards_candidate_index, 0)
        self.key('end')
        self.assertIn('Metric 099', '\n'.join(self.draw()))
        self.key('down')
        self.assertEqual(self.app.cards_candidate_index, 99)
        self.key('enter')
        self.assertEqual(self.app.config['cards_keys'], [self.keys[-1]])

    def test_command_palette_home_end_pages_and_enter_use_visible_selection(self):
        self.app._dispatch('command_palette.open')
        self.draw()
        visible = [hit for hit in self.app.hits if hit.action == 'palette_command']
        self.assertEqual(len(visible), 3)
        self.key('pagedown')
        self.assertEqual(self.app.overlay_index, 3)
        self.draw()
        self.assertTrue(any(hit.action == 'palette_command' and hit.payload == COMMANDS[3].id for hit in self.app.hits))
        self.key('end')
        self.draw()
        self.assertEqual(self.app.overlay_index, len(COMMANDS) - 1)
        self.assertTrue(any(hit.action == 'palette_command' and hit.payload == COMMANDS[-1].id for hit in self.app.hits))
        self.key('home')
        self.key('down')
        self.key('enter')
        self.assertEqual(self.app.view, 'sensors')
        self.assertIsNone(self.app.overlay)

    def test_picker_navigation_recomputes_page_size_after_resize_and_clamps_empty_search(self):
        for overlay, action in (('palette', 'palette_command'), ('cards_edit', 'cards_candidate')):
            with self.subTest(overlay=overlay):
                self.app.overlay = overlay
                self.app.overlay_query = ''
                self.draw(100, 30)
                page_size = len([hit for hit in self.app.hits if hit.action == action])
                self.key('home')
                self.key('pagedown')
                index = self.app.overlay_index if overlay == 'palette' else self.app.cards_candidate_index
                self.assertEqual(index, page_size)
                self.draw(40, 10)
                self.key('home')
                self.key('pagedown')
                index = self.app.overlay_index if overlay == 'palette' else self.app.cards_candidate_index
                self.assertEqual(index, 3 if overlay == 'palette' else 2)
                self.app._handle_event(Event('text', text='this cannot match any reading or command'))
                for key in ('end', 'pagedown', 'home', 'pageup', 'up', 'down', 'enter'):
                    self.key(key)
                    self.draw()
                self.assertEqual(self.app.overlay_index if overlay == 'palette' else self.app.cards_candidate_index, 0)
                self.assertEqual(self.app.overlay, overlay)

    def test_page_by_page_reading_never_skips_text_at_either_terminal_size(self):
        paragraphs = [f'Unique line {index:03}' for index in range(71)]
        for target in ('help', 'source'):
            for width, height in ((40, 10), (100, 30)):
                for hidden in (False, True):
                    with self.subTest(target=target, size=(width, height), hidden=hidden):
                        self.app.view = target
                        self.app.tile_scroll[target] = 0
                        observed = set()
                        previous_offset = -1
                        while previous_offset != self.app.tile_scroll[target]:
                            previous_offset = self.app.tile_scroll[target]
                            canvas = Canvas(width, height)
                            page = ShiftedCanvas(canvas, -2) if hidden else canvas
                            self.app._draw_text_page(page, width, height + 4 if hidden else height, paragraphs, target)
                            observed.update(''.join(cell.char for cell in row).strip() for row in canvas.cells)
                            self.key('pagedown')
                            # Rendering clamps the end after the last page.
                            self.app._draw_text_page(page, width, height + 4 if hidden else height, paragraphs, target)
                        self.assertTrue(set(paragraphs) <= observed)
                        self.key('home')
                        self.assertEqual(self.app.tile_scroll[target], 0)
                        self.key('pageup')
                        self.assertEqual(self.app.tile_scroll[target], 0)


if __name__ == '__main__':
    unittest.main()
