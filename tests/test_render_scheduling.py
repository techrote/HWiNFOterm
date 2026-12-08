"""The real UI loop redraws on changes and keeps time-dependent states timely."""

import io
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class Clock:
    now = 100.0

    def monotonic(self):
        return self.now

    def wall(self):
        return 1_700_000_000.0 + self.now


class ScheduledTerminal:
    def __init__(self, clock, actions):
        self.clock = clock
        self.actions = sorted(actions, key=lambda action: action[0])
        self.size = (80, 24)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def next_event(self, timeout):
        at, callback = self.actions[0]
        until = self.clock.now + timeout
        if at <= until + 1e-9:
            self.clock.now = at
            self.actions.pop(0)
            return callback()
        self.clock.now = until
        return None


class RenderSchedulingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.clock = Clock()
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True, colour_mode="mono")
        self.app.store = TelemetryStore(monotonic_clock=self.clock.monotonic, wall_clock=self.clock.wall, source_mode="demo")
        self.app._save = Mock()
        self.reading = demo_snapshot(1).readings["demo:cpu_temp"]
        self.sequence = 0
        self.frames = []
        self.app.reader = Mock()
        self.app.reader.start.side_effect = lambda: self.sample(90.0)

    def sample(self, value):
        self.sequence += 1
        reading = replace(self.reading, value=value)
        self.app.store.ingest(Snapshot(self.sequence, {reading.key: reading}))
        self.app.store.notify_update(self.app._source_updated.set)

    def run_loop(self, actions=(), stop=0.8, after_frame=None):
        scheduled = [(100.0 + at, callback) for at, callback in actions]
        scheduled.append((100.0 + stop, lambda: Event("eof")))
        terminal = ScheduledTerminal(self.clock, scheduled)
        self.terminal = terminal
        render = self.app._render_frame

        def draw(width, height, records, status):
            render(width, height, records, status)
            self.frames.append({
                "at": self.clock.now - 100.0, "size": (width, height), "state": status.state,
                "value": records[self.reading.key].value, "view": self.app.view,
                "screen": "\n".join("".join(cell.char for cell in row) for row in self.app.previous_frame),
            })
            if after_frame:
                after_frame(len(self.frames))

        with patch("hwinfo_term.tui.TerminalSession", return_value=terminal), \
                patch("hwinfo_term.tui.shutil.get_terminal_size", side_effect=lambda fallback: terminal.size), \
                patch("hwinfo_term.tui.time.monotonic", side_effect=self.clock.monotonic), \
                patch("hwinfo_term.tui.time.time", side_effect=self.clock.wall), \
                patch("hwinfo_term.tui.sys.stdout", new_callable=io.StringIO), \
                patch.object(self.app, "_render_frame", side_effect=draw):
            self.assertEqual(self.app.run(), 0)
        self.app.reader.stop.assert_called_once()

    def test_idle_canvas_is_not_rebuilt_for_every_input_poll(self):
        self.run_loop(stop=2.2)
        self.assertEqual(len(self.frames), 3)
        self.assertEqual([round(frame["at"], 3) for frame in self.frames], [0.0, 1.0, 2.0])

    def test_provider_changes_and_errors_redraw_without_record_count_changes(self):
        def fail_source():
            self.app.store.source_error("provider unavailable")
            self.app.store.notify_update(self.app._source_updated.set)

        self.run_loop(actions=[(.12, lambda: self.sample(72.0)), (.3, fail_source), (.42, lambda: self.sample(65.0))])
        self.assertEqual([frame["value"] for frame in self.frames], [90.0, 72.0, 72.0, 65.0])
        self.assertEqual([frame["state"] for frame in self.frames], ["demo", "demo", "unavailable", "demo"])
        self.assertLess(self.frames[-1]["at"], .5)

    def test_update_during_render_is_not_lost(self):
        self.run_loop(stop=.2, after_frame=lambda count: self.sample(61.0) if count == 1 else None)
        self.assertEqual([frame["value"] for frame in self.frames], [90.0, 61.0])
        self.assertLessEqual(self.frames[-1]["at"], .081)

    def test_stale_boundary_redraws_and_resets_pending_watch_without_new_sample(self):
        self.app.store.set_limits(900.0, 1.15)
        self.app.config["watches"] = [{
            "id": "hot", "sensor": self.reading.key, "label": "CPU", "above": 85.0,
            "below": 75.0, "duration": 5.0, "active": False, "since": None,
        }]
        self.run_loop(stop=1.3)
        self.assertEqual(self.frames[-1]["state"], "stale")
        self.assertLessEqual(self.frames[-1]["at"], 1.16)
        self.assertIsNone(self.app.config["watches"][0]["since"])
        self.assertFalse(self.app.config["watches"][0]["active"])

    def test_transient_message_expires_at_its_deadline(self):
        self.app.status_message = "Transient notice"
        self.app.status_deadline = 100.37
        self.run_loop(stop=.5)
        self.assertIn("Transient notice", self.frames[0]["screen"])
        self.assertNotIn("Transient notice", self.frames[-1]["screen"])
        self.assertAlmostEqual(self.frames[-1]["at"], .37)

    def test_deadlines_crossed_during_slow_frame_are_refreshed_immediately(self):
        self.app.store.set_limits(900.0, 1.15)
        self.app.status_message = "Short notice"
        self.app.status_deadline = 100.37

        def slow_first_frame(count):
            if count == 1:
                self.clock.now = 101.16

        self.run_loop(stop=1.3, after_frame=slow_first_frame)
        self.assertEqual(self.frames[-1]["state"], "stale")
        self.assertNotIn("Short notice", self.frames[-1]["screen"])
        self.assertLess(self.frames[-1]["at"], 1.17)

    def test_input_dialog_and_terminal_resize_invalidate_immediately(self):
        def resize(size):
            self.terminal.size = size

        self.run_loop(actions=[
            (.1, lambda: Event("text", text="2", key="2")),
            (.2, lambda: resize((40, 10))),
            (.3, lambda: Event("key", key="f3")),
            (.4, lambda: resize((100, 30))),
            (.5, lambda: Event("key", key="escape")),
        ], stop=.6)
        self.assertEqual([frame["size"] for frame in self.frames], [(80, 24), (80, 24), (40, 10), (40, 10), (100, 30), (100, 30)])
        self.assertEqual(self.frames[1]["view"], "sensors")
        self.assertIn("SETTINGS", self.frames[3]["screen"])
        self.assertIn("SETTINGS", self.frames[4]["screen"])
        self.assertNotIn("SETTINGS", self.frames[5]["screen"])

    def test_elapsed_time_axis_continues_moving_without_source_updates(self):
        self.app.config["history_x_axis"] = "time"
        self.run_loop(stop=.8)
        self.assertEqual([round(frame["at"], 3) for frame in self.frames], [0.0, .25, .5, .75])

    def test_frozen_replay_does_not_request_moving_chart_refreshes(self):
        self.app.store = TelemetryStore(source_mode="replay")
        self.app.store.complete_replay()
        self.app.config["history_x_axis"] = "time"
        self.app.reader.finished = True
        self.assertEqual(self.app._refresh_delay(self.app.store.snapshot()[1]), 1.0)


if __name__ == "__main__":
    unittest.main()
