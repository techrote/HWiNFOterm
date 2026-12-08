"""The Source page reports the recording's provenance without reopening files."""

import json
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.sessions import SessionWriter
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class ReplayProvenanceUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.recording = self.path / "recording.jsonl"

    def write_recording(self, *, end="size", **metadata):
        options = dict(created_at=1_700_000_000.0, query='kind:temperature -sensor:"GPU board"',
                       keys=("demo:cpu_temp", "not-present"), max_bytes=8192)
        options.update(metadata)
        snapshot = demo_snapshot(1)
        snapshot = Snapshot(snapshot.poll_time, {"demo:cpu_temp": snapshot.readings["demo:cpu_temp"]})
        with SessionWriter(self.recording, "simulated-demo", 1.25, 12.0, **options) as writer:
            writer.snapshot(snapshot, 0.0, 1_700_000_000.0, "demo", True)
            if end is not None:
                writer.finish(0.0, end)

    def replay(self):
        app = TUIApp(self.path / "state", deepcopy(DEFAULT_CONFIG), replay_path=self.recording, replay_speed=100.0)
        self.addCleanup(app.reader.stop)
        app.reader.start()
        app.reader.thread.join(2.0)
        self.assertFalse(app.reader.thread.is_alive())
        return app

    def source(self, app, width=150, height=60):
        canvas = Canvas(width, height)
        app.hits = []
        app._draw_source_page(canvas, width, height, *app.store.snapshot())
        return screen(canvas)

    def test_original_provider_selection_timing_and_size_stop_are_visible(self):
        self.write_recording()
        app = self.replay()
        with patch.object(Path, "open", side_effect=AssertionError("Source must use worker metadata, not reread the file")):
            text = self.source(app)
        for expected in ("Original provider: Synthetic demo (simulated-demo)",
                         "Captured at (UTC): 2023-11-14T22:13:20+00:00", "Recorder version:",
                         "Recorded poll interval: 1.25 s", "Recorded stale timeout: 12 s",
                         'Capture filter: kind:temperature -sensor:"GPU board"',
                         "Requested keys (2): demo:cpu_temp, not-present",
                         "Filter and explicit keys both apply", "Requested byte budget: 8,192 bytes",
                         "File validation: Complete recording", "Recording ended: Requested byte budget reached"):
            self.assertIn(expected, text)

    def test_old_recording_does_not_claim_an_unfiltered_capture(self):
        self.write_recording()
        lines = self.recording.read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        header.pop("selection")
        header.pop("max_bytes")
        lines[0] = json.dumps(header)
        self.recording.write_text("\n".join(lines) + "\n", encoding="utf-8")
        text = self.source(self.replay())
        self.assertIn("Capture selection: Unknown (older recording)", text)
        self.assertIn("Requested byte budget: Not recorded", text)
        self.assertNotIn("All readings requested", text)

    def test_explicit_empty_selection_is_distinct_from_unknown_metadata(self):
        self.write_recording(query="", keys=())
        text = self.source(self.replay())
        self.assertIn("Capture selection: All readings requested", text)
        self.assertNotIn("Unknown (older recording)", text)

    def test_incomplete_and_invalid_recordings_never_claim_validated_completion(self):
        self.write_recording(end=None)
        text = self.source(self.replay())
        self.assertIn("File validation: Incomplete recording", text)
        self.assertIn("Recording ended: End marker missing", text)
        with self.recording.open("a", encoding="utf-8") as output:
            output.write('{"type":"end","elapsed":0,"observed_at":1700000000,"reason":"complete"}\n')
            output.write('{"type":"unexpected"}\n')
        text = self.source(self.replay())
        self.assertIn("File validation: Invalid recording", text)
        self.assertIn("Recording ended: File validation failed", text)
        self.assertNotIn("File validation: Complete recording", text)
        self.assertIn("Original provider: Synthetic demo", text)

    def test_loading_and_paused_recordings_keep_completion_pending(self):
        snapshot = demo_snapshot(1)
        with SessionWriter(self.recording, "simulated-demo", .75, 10.0) as writer:
            writer.snapshot(snapshot, 0.0, 1_700_000_000.0, "demo", True)
            writer.finish(3600.0, "duration")
        app = TUIApp(self.path / "state", deepcopy(DEFAULT_CONFIG), replay_path=self.recording)
        self.addCleanup(app.reader.stop)
        self.assertIn("Recording header: Loading", self.source(app))
        app._open_settings()
        canvas = Canvas(40, 10)
        app._draw_settings(canvas, 40, 10)
        self.assertIn("Loading", screen(canvas))
        ready = threading.Event()

        def updated():
            if not app.reader.paused:
                app.reader.set_paused(True)
            ready.set()

        app.reader.on_update = updated
        app.reader.start()
        self.assertTrue(ready.wait(2.0))
        text = self.source(app)
        self.assertIn("Playback: Paused", text)
        self.assertIn("File validation: Pending", text)
        self.assertNotIn("Recording ended:", text)
        self.assertIn("Recorded stale timeout: 10 s", text)

    def test_minimum_terminal_scroll_reaches_recording_metadata_and_end_reason(self):
        self.write_recording()
        app = self.replay()
        app.view = "source"
        visible = []
        for offset in range(200):
            app.tile_scroll["source"] = offset
            rows = self.source(app, 40, 10).splitlines()[5:8]
            visible.append(" ".join(" ".join(rows).split()))
            if app.tile_scroll["source"] < offset:
                break
        self.assertLess(offset, 199, "Source page did not reach its end")
        text = "\n".join(visible)
        self.assertIn("Original provider: Synthetic demo", text)
        self.assertIn("Recorded stale timeout: 12 s", text)
        self.assertIn("Requested keys (2):", text)
        self.assertIn("Requested byte budget: 8,192 bytes", text)
        self.assertIn("byte budget reached", text)
        app._handle_event(Event("key", key="home"))
        self.assertEqual(app.tile_scroll["source"], 0)
        self.assertTrue(all(0 <= hit.x and hit.x + hit.width <= 40 for hit in app.hits))

    def test_large_key_selection_has_an_explicitly_bounded_preview(self):
        keys = tuple(f"sensor:{index:05}:" + "x" * 115 for index in range(10_000))
        self.write_recording(query="", keys=keys, max_bytes=None)
        app = self.replay()
        details = dict(app._replay_provenance_details())
        preview = details["Requested keys (10,000)"]
        self.assertIn(keys[0], preview)
        self.assertIn(keys[7], preview)
        self.assertNotIn(keys[8], preview)
        self.assertIn("9,992 more in recording", preview)
        self.assertLess(len(preview), 1100)


if __name__ == "__main__":
    unittest.main()
