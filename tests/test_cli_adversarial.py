"""Independent malformed-input and CLI dispatch regressions."""

import copy
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main
from hwinfo_term.sessions import SessionError, inspect_session


ROOT = Path(__file__).resolve().parents[1]


def recorded_fixture():
    """Literal wire-format fixture, independent of the recording writer."""
    return [
        {"type": "header", "format": "hwinfo-term-session", "version": 1,
         "provider": "HWiNFO-SM2", "application_version": "0.2.0", "created_at": 1700000000,
         "poll_interval": 0.25, "stale_after": 5},
        {"type": "snapshot", "elapsed": 0, "observed_at": 1700000000, "poll_time": 123,
         "state": "connected", "fresh": True, "readings": [
             {"key": "00000001:0:00000002", "sensor_id": 1, "sensor_instance": 0, "reading_id": 2,
              "sensor": "CPU 温度", "label": "Temperature", "unit": "°C", "kind": "temperature",
              "value": 70.0, "minimum": None, "maximum": 80.0, "average": 65.0},
         ]},
        {"type": "error", "elapsed": 0.25, "observed_at": 1700000000.25, "message": "provider stopped"},
        {"type": "end", "elapsed": 0.5, "observed_at": 1700000000.5, "reason": "samples"},
    ]


class AdversarialSessionTests(unittest.TestCase):
    def test_every_schema_field_handles_hostile_primitive_types_without_crashing(self):
        variants = (None, True, False, {}, [], 0, -1, 0.5, "", "x", "connected",
                    float("inf"), float("nan"), 1e308, 2**1024, ["connected"],
                    {"state": "connected"}, "\ud800", "\x1b[2J\r\n=SUM(A1)")
        original = recorded_fixture()
        fields = [(index, None, key) for index, row in enumerate(original) for key in row]
        fields.extend((1, "reading", key) for key in original[1]["readings"][0])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mutated.jsonl"
            for index, scope, key in fields:
                for value in variants:
                    with self.subTest(record=index, scope=scope, field=key, value_type=type(value).__name__):
                        document = copy.deepcopy(original)
                        target = document[index] if scope is None else document[index]["readings"][0]
                        target[key] = value
                        path.write_text("".join(json.dumps(row, ensure_ascii=True) + "\n" for row in document), encoding="ascii")
                        try:
                            inspect_session(path)
                        except SessionError:
                            pass
                        # Valid replacements may be accepted. Invalid replacements
                        # must never escape as TypeError/OverflowError/KeyError.

    def test_mutually_exclusive_modes_fail_before_source_or_tui_side_effects(self):
        modes = (["--scan"], ["--once"], ["--doctor"], ["--record", "capture.jsonl"],
                 ["--summary"], ["--export-csv", "export.csv"])
        for first, second in itertools.combinations(modes, 2):
            with self.subTest(first=first, second=second), patch("hwinfo_term.cli.read_snapshot") as read, patch("hwinfo_term.cli.TUIApp") as app:
                with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    main([*first, *second])
                self.assertEqual(raised.exception.code, 2)
                read.assert_not_called()
                app.assert_not_called()

    def test_invalid_modifier_combinations_fail_before_source_access(self):
        arguments = (
            ["--json"], ["--duration", "1"], ["--samples", "3"], ["--speed", "2"],
            ["--sensor", "anything"], ["--summary"], ["--export-csv", "out.csv"],
            ["--demo", "--replay", "session.jsonl"], ["--replay", "session.jsonl", "--record", "new.jsonl"],
            ["--demo", "--record", "new.jsonl", "--duration", "0"],
            ["--demo", "--record", "new.jsonl", "--duration", "nan"],
            ["--demo", "--record", "new.jsonl", "--samples", "0"],
            ["--replay", "session.jsonl", "--speed", "100.01"],
            ["--replay", "session.jsonl", "--speed", "0.09"],
            ["--replay", "session.jsonl", "--stale-after", "30"],
            ["--replay", "session.jsonl", "--poll-interval", "1"],
            ["--doctor", "--sensor", "anything"], ["--summary", "--sensor", "anything"],
        )
        for arguments in arguments:
            with self.subTest(arguments=arguments), patch("hwinfo_term.cli.read_snapshot") as read:
                with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    main(arguments)
                self.assertEqual(raised.exception.code, 2)
                read.assert_not_called()

    def test_actual_cli_help_and_unicode_json_survive_legacy_redirected_encodings(self):
        # Do not use -I here: it intentionally disables PYTHONIOENCODING. The
        # source bootstrap still selects this checkout explicitly, and -B
        # avoids writing bytecode during the external-process witness.
        command = [sys.executable, "-B", str(ROOT / "hwinfo-term.py")]
        with tempfile.TemporaryDirectory(prefix="hwinfo encoding ") as directory:
            root = Path(directory)
            recording = root / "unicode.jsonl"
            recording.write_text("".join(json.dumps(row, ensure_ascii=True) + "\n" for row in recorded_fixture()), encoding="ascii")
            for encoding in ("ascii", "cp850", "cp932"):
                with self.subTest(encoding=encoding):
                    environment = dict(os.environ, PYTHONIOENCODING=encoding + ":strict")
                    help_result = subprocess.run([*command, "--help"], cwd=root, env=environment, capture_output=True, timeout=20)
                    self.assertEqual(help_result.returncode, 0, help_result.stderr)
                    self.assertFalse(help_result.stderr)
                    self.assertIn("--replay", help_result.stdout.decode(encoding))
                    self.assertIn("--record", help_result.stdout.decode(encoding))
                    invalid = subprocess.run([*command, "--color", "unknown 温度🔥"], cwd=root, env=environment, capture_output=True, timeout=20)
                    self.assertEqual(invalid.returncode, 2, invalid.stderr)
                    self.assertNotIn(b"Traceback", invalid.stderr)
                    self.assertIn("invalid choice", invalid.stderr.decode(encoding))
                    snapshot = subprocess.run([*command, "--replay", str(recording), "--once", "--json"], cwd=root, env=environment, capture_output=True, timeout=20)
                    self.assertEqual(snapshot.returncode, 0, snapshot.stderr)
                    self.assertTrue(snapshot.stdout.isascii())
                    document = json.loads(snapshot.stdout)
                    self.assertEqual(document["readings"][0]["sensor"], "CPU 温度")
                    self.assertEqual(document["readings"][0]["unit"], "°C")
                    self.assertTrue(document["historical"])


if __name__ == "__main__":
    unittest.main()
