"""Startup reports must describe the same settings the selected source uses."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main
from hwinfo_term.config import DEFAULT_CONFIG, startup_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.sessions import SessionWriter


class EffectiveDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.saved = deepcopy(DEFAULT_CONFIG)
        self.saved.update(poll_interval=0.4, stale_after=70.0, history_seconds=300,
                          colour_mode="truecolor", ascii=False, mouse=True)
        self.config = self.state / "config.json"
        self.original = json.dumps(self.saved).encode("utf-8")
        self.config.write_bytes(self.original)

    def doctor(self, *arguments):
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.read_snapshot") as live:
            status = main(["--doctor", "--json", "--state-dir", str(self.state), *arguments])
        live.assert_not_called()
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertEqual(list(self.state.iterdir()), [self.config])
        return status, json.loads(output.getvalue())

    def recording(self):
        path = self.root / "capture.jsonl"
        with SessionWriter(path, "simulated-demo", 2.5, 11.0, created_at=1_700_000_000.0) as writer:
            writer.snapshot(demo_snapshot(1), 0.0, 1_700_000_000.0, "demo", True)
            writer.finish(3.0, "complete")
        return path

    def test_replay_reports_recorded_timing_and_separately_retains_saved_preferences(self):
        status, report = self.doctor("--replay", str(self.recording()), "--history-seconds", "600", "--ascii")
        self.assertEqual(status, 0)
        self.assertEqual(report["settings"]["poll_interval"], 2.5)
        self.assertEqual(report["settings"]["stale_after"], 11.0)
        self.assertEqual(report["saved_settings"]["poll_interval"], 0.4)
        self.assertEqual(report["saved_settings"]["stale_after"], 70.0)
        self.assertEqual(report["settings_origin"]["poll_interval"], "recording")
        self.assertEqual(report["settings_origin"]["stale_after"], "recording")
        self.assertEqual(report["settings"]["history_seconds"], 600)
        self.assertEqual(report["settings_origin"]["history_seconds"], "command line")
        self.assertTrue(report["settings"]["ascii"])
        self.assertFalse(report["saved_settings"]["ascii"])
        self.assertTrue(report["source"]["historical"])

    def test_command_line_effective_settings_match_dashboard_startup_and_preserve_disk(self):
        options = ["--demo", "--poll-interval", "0.01", "--stale-after", "1000",
                   "--history-seconds", "1", "--color", "mono", "--ascii", "--no-mouse"]
        status, report = self.doctor(*options)
        expected = {"poll_interval": 0.25, "stale_after": 120.0, "history_seconds": 30,
                    "colour_mode": "mono", "ascii": True, "mouse": False}
        self.assertEqual(status, 0)
        self.assertEqual(report["settings"], expected)
        self.assertEqual(set(report["settings_origin"].values()), {"command line"})
        with patch("hwinfo_term.cli.sys.stdin.isatty", return_value=True), patch(
            "hwinfo_term.cli.sys.stdout.isatty", return_value=True
        ), patch("hwinfo_term.cli.TUIApp") as app:
            app.return_value.run.return_value = 0
            self.assertEqual(main(["--state-dir", str(self.state), *options]), 0)
        dashboard = app.call_args.kwargs["config"]
        self.assertEqual({key: dashboard[key] for key in expected}, expected)
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_plain_replay_diagnostic_identifies_effective_timing_origin(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(["--doctor", "--replay", str(self.recording()), "--state-dir", str(self.state)])
        self.assertEqual(result, 0)
        self.assertIn("poll interval 2.5 s (recording)", output.getvalue())
        self.assertIn("stale timeout 11.0 s (recording)", output.getvalue())
        self.assertNotIn("70.0 s", output.getvalue())

    def test_invalid_replay_does_not_report_saved_timing_as_active_source_timing(self):
        path = self.recording()
        with path.open("a", encoding="utf-8") as stream:
            stream.write("invalid trailing record\n")
        status, report = self.doctor("--replay", str(path))
        self.assertEqual(status, 2)
        self.assertIsNone(report["settings"]["poll_interval"])
        self.assertIsNone(report["settings"]["stale_after"])
        self.assertEqual(report["settings_origin"]["stale_after"], "unavailable")
        self.assertEqual(report["saved_settings"]["stale_after"], 70.0)
        self.assertTrue(report["source"]["historical"])

    def test_no_options_leave_normalized_saved_settings_effective(self):
        status, report = self.doctor("--demo")
        self.assertEqual(status, 0)
        self.assertEqual(report["settings"], report["saved_settings"])
        self.assertEqual(set(report["settings_origin"].values()), {"saved/defaults"})

    def test_startup_options_do_not_mutate_loaded_configuration(self):
        actual = startup_config(self.saved, poll_interval=9.0, stale_after=0.1,
                                history_seconds=999_999, colour_mode="16", ascii_only=True, mouse=False)
        self.assertIsNot(actual, self.saved)
        self.assertEqual((actual["poll_interval"], actual["stale_after"], actual["history_seconds"]), (5.0, 1.0, 86_400))
        self.assertEqual((self.saved["poll_interval"], self.saved["stale_after"], self.saved["history_seconds"]), (0.4, 70.0, 300))


if __name__ == "__main__":
    unittest.main()
