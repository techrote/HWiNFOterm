"""Empty History describes its actual source instead of promising HWiNFO data."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.sessions import SessionWriter
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class EmptyHistorySourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def check_frames(self, app, message):
        for width, height in ((40, 10), (120, 30)):
            for hidden in (False, True):
                with self.subTest(size=(width, height), hidden=hidden):
                    app.config['chrome_hidden'] = hidden
                    app.view = 'history'
                    with redirect_stdout(io.StringIO()):
                        app._render_frame(width, height, *app.store.snapshot())
                    rows = [''.join(cell.char for cell in row) for row in app.previous_frame]
                    self.assertIn(message, '\n'.join(rows))
                    self.assertNotIn('History appears after', '\n'.join(rows))
                    self.assertIn('[6 Source]', '\n'.join(rows))
                    source = next(hit for hit in reversed(app.hits) if hit.action == 'command' and hit.payload == 'view.source')
                    self.assertTrue(0 <= source.x and source.x + source.width <= width and 0 <= source.y < height)
                    app._handle_event(Event('mouse', action='press', button=0, x=source.x, y=source.y))
                    self.assertEqual(app.view, 'source')

    def test_live_and_demo_cold_or_unavailable_history_offer_source_diagnostics(self):
        for demo, message in ((False, 'No HWiNFO readings available'), (True, 'No synthetic readings available')):
            with self.subTest(demo=demo):
                app = TUIApp(self.path / str(demo), deepcopy(DEFAULT_CONFIG), demo=demo)
                self.check_frames(app, message)
                app.store.source_error('Synthetic qualification outage')
                self.check_frames(app, message)

    def test_valid_replay_with_only_empty_fresh_frames_reports_completion_truthfully(self):
        path = self.path / 'empty.jsonl'
        with SessionWriter(path, 'simulated-demo', .75, 5.0, created_at=1_700_000_000.0) as writer:
            writer.snapshot(Snapshot(1, {}), 0.0, 1_700_000_000.0, 'demo', True)
            writer.finish(0.0, 'samples')
        app = TUIApp(self.path / 'replay-state', deepcopy(DEFAULT_CONFIG), replay_path=path, replay_speed=100.0)
        self.addCleanup(app.reader.stop)
        app.reader.start()
        app.reader.thread.join(2.0)
        self.assertFalse(app.reader.thread.is_alive())
        self.assertTrue(app.reader.info.complete)
        records, status = app.store.snapshot()
        self.assertEqual(records, {})
        self.assertEqual(status.sample_count, 1)
        self.check_frames(app, 'Replay ended: no readings available')

    def test_loading_or_failed_replay_does_not_promise_live_provider_data(self):
        path = self.path / 'invalid.jsonl'
        path.write_text('{invalid', encoding='utf-8')
        app = TUIApp(self.path / 'failed-state', deepcopy(DEFAULT_CONFIG), replay_path=path)
        self.addCleanup(app.reader.stop)
        self.check_frames(app, 'No recorded readings available')
        app.reader.start()
        app.reader.thread.join(2.0)
        self.assertFalse(app.reader.thread.is_alive())
        self.assertFalse(app.reader.info.complete)
        self.check_frames(app, 'No recorded readings available')


if __name__ == '__main__':
    unittest.main()
