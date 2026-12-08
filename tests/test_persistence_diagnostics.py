"""Persistence failures and recovered capture timing remain visible to users."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.cli import main
from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.sessions import inspect_session
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class ExitTerminal:
    def __init__(self):
        self.restored = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.restored = True

    def next_event(self, _):
        return Event("eof")


class PersistenceDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-persistence-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def app(self, path, *, config=None, warning=None):
        app = TUIApp(path, deepcopy(DEFAULT_CONFIG) if config is None else config,
                     config_error=warning, demo=True, colour_mode="mono")
        app.reader = Mock()
        return app

    def exit_app(self, app, error=None):
        terminal = ExitTerminal()
        writes = []

        class Errors(io.StringIO):
            def write(inner, text):
                writes.append((terminal.restored, app.reader.stop.called))
                return super().write(text)

        output = Errors() if error is None else error
        with patch("hwinfo_term.tui.TerminalSession", return_value=terminal), \
                patch.object(app, "_render_frame"), redirect_stdout(io.StringIO()), redirect_stderr(output):
            result = app.run()
        self.assertTrue(terminal.restored)
        app.reader.stop.assert_called_once()
        self.assertTrue(all(restored and stopped for restored, stopped in writes))
        return result, output

    def test_first_quit_time_save_failure_is_durable_and_returns_nonzero(self):
        path = self.directory / "state-is-a-file"
        path.write_text("existing unrelated bytes", encoding="utf-8")
        app = self.app(path)
        result, error = self.exit_app(app)
        self.assertEqual(result, 2)
        self.assertIn("Could not save settings", error.getvalue())
        self.assertIn("state-is-a-file", error.getvalue())
        self.assertEqual(len(error.getvalue().splitlines()), 1)
        self.assertIsNotNone(app.save_error)
        self.assertEqual(path.read_text(encoding="utf-8"), "existing unrelated bytes")

    def test_successful_final_retry_clears_a_previous_save_failure(self):
        path = self.directory / "state"
        app = self.app(path)
        app.filter_text = "sensor:CPU"
        with patch("hwinfo_term.tui.save_config", side_effect=OSError("temporary storage failure")):
            self.assertFalse(app._save())
        result, error = self.exit_app(app)
        self.assertEqual((result, error.getvalue(), app.save_error), (0, "", None))
        config, warning = load_config(path)
        self.assertIsNone(warning)
        self.assertEqual(config["filter_text"], "sensor:CPU")

    def test_load_warning_does_not_overwrite_damaged_settings_on_unchanged_exit(self):
        path = self.directory / "state"
        path.mkdir()
        primary = path / "config.json"
        primary.write_text("{damaged", encoding="utf-8")
        config, warning = load_config(path)
        self.assertIsNotNone(warning)
        app = self.app(path, config=config, warning=warning)
        with patch("hwinfo_term.tui.save_config") as save:
            result, _ = self.exit_app(app)
        save.assert_not_called()
        self.assertEqual(result, 0)
        self.assertEqual(primary.read_text(encoding="utf-8"), "{damaged")

    def test_existing_failed_save_is_reported_when_load_warning_blocks_automatic_retry(self):
        app = self.app(self.directory / "state", warning="Recovered configuration from backup")
        with patch("hwinfo_term.tui.save_config", side_effect=OSError("disk remains full")) as save:
            self.assertFalse(app._save())
            result, error = self.exit_app(app)
        save.assert_called_once()
        self.assertEqual(result, 2)
        self.assertIn("disk remains full", error.getvalue())

    def test_exit_error_removes_terminal_controls_and_escapes_unsupported_codepage_text(self):
        app = self.app(self.directory / "state")
        buffer = io.BytesIO()
        error = io.TextIOWrapper(buffer, encoding="cp1252")
        self.addCleanup(error.close)
        with patch("hwinfo_term.tui.save_config", side_effect=OSError("unwritable 温度\x1b[2J\nforged status")):
            result, _ = self.exit_app(app, error)
        error.flush()
        message = buffer.getvalue().decode("cp1252")
        self.assertEqual(result, 2)
        self.assertIn("Could not save settings", message)
        self.assertIn("\\u6e29\\u5ea6", message)
        self.assertNotIn("\x1b", message)
        self.assertEqual(len(message.splitlines()), 1)

    def test_recording_reports_recovered_settings_and_the_actual_capture_timing(self):
        path = self.directory / "state"
        path.mkdir()
        primary = path / "config.json"
        primary.write_text("{damaged", encoding="utf-8")
        backup = path / "config.json.bak"
        config = deepcopy(DEFAULT_CONFIG)
        config.update(poll_interval=3.5, stale_after=40.0)
        backup.write_text(json.dumps(config), encoding="utf-8")
        original = {item.name: item.read_bytes() for item in path.iterdir()}
        session = self.directory / "capture.jsonl"
        error = io.StringIO()
        with redirect_stderr(error):
            result = main(["--demo", "--state-dir", str(path), "--record", str(session), "--samples", "1"])
        header = inspect_session(session).header
        self.assertEqual((result, header.poll_interval, header.stale_after), (0, 3.5, 40.0))
        text = error.getvalue()
        self.assertIn("Recovered configuration from backup", text)
        self.assertIn("3.5", text)
        self.assertIn("40", text)
        self.assertLess(text.index("Recovered configuration"), text.index("Saved "))
        self.assertEqual({item.name: item.read_bytes() for item in path.iterdir()}, original)

    def test_recording_reports_fallback_defaults_without_rewriting_corrupt_config(self):
        path = self.directory / "state"
        path.mkdir()
        primary = path / "config.json"
        primary.write_text("{damaged", encoding="utf-8")
        session = self.directory / "capture.jsonl"
        error = io.StringIO()
        with redirect_stderr(error):
            result = main(["--demo", "--state-dir", str(path), "--record", str(session), "--samples", "1"])
        header = inspect_session(session).header
        self.assertEqual((result, header.poll_interval, header.stale_after),
                         (0, DEFAULT_CONFIG["poll_interval"], DEFAULT_CONFIG["stale_after"]))
        self.assertIn("Could not read config.json", error.getvalue())
        self.assertIn(str(DEFAULT_CONFIG["poll_interval"]), error.getvalue())
        self.assertEqual(primary.read_text(encoding="utf-8"), "{damaged")
        self.assertEqual([item.name for item in path.iterdir()], ["config.json"])

    def test_explicit_recording_timing_overrides_recovery_and_is_reported_without_rounding(self):
        path = self.directory / "state"
        path.mkdir()
        primary = path / "config.json"
        primary.write_text("{damaged", encoding="utf-8")
        session = self.directory / "capture.jsonl"
        interval, stale = "1.234567891234", "11.234567891234"
        error = io.StringIO()
        with redirect_stderr(error):
            result = main(["--demo", "--state-dir", str(path), "--record", str(session), "--samples", "1",
                           "--poll-interval", interval, "--stale-after", stale])
        header = inspect_session(session).header
        self.assertEqual((result, header.poll_interval, header.stale_after), (0, float(interval), float(stale)))
        self.assertIn("Could not read config.json", error.getvalue())
        self.assertIn(interval, error.getvalue())
        self.assertIn(stale, error.getvalue())
        self.assertEqual(primary.read_text(encoding="utf-8"), "{damaged")


if __name__ == "__main__":
    unittest.main()
