import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import build_parser, main
from hwinfo_term.config import DEFAULT_CONFIG, save_config
from hwinfo_term.hwinfo import MAX_READING_KEY_LENGTH, Reading, Snapshot
from hwinfo_term.queries import MAX_QUERY_LENGTH
from hwinfo_term.sessions import capture_session


class CLISelectionBoundsTests(unittest.TestCase):
    def test_full_query_and_key_are_preserved_at_shared_boundaries(self):
        query = 'label:"' + "a" * (MAX_QUERY_LENGTH - 8) + '"'
        key = "k" * MAX_READING_KEY_LENGTH
        args = build_parser().parse_args(["--once", "--filter", query, "--sensor", key])
        self.assertEqual(len(query), MAX_QUERY_LENGTH)
        self.assertEqual(args.filter, query)
        self.assertEqual(args.sensor, [key])

    def test_invalid_selection_fails_before_any_source_or_configuration_io(self):
        invalid = [("--filter", "a" * (MAX_QUERY_LENGTH + 1)), ("--filter", "label:\ud800"),
                   ("--sensor", ""), ("--sensor", "k" * (MAX_READING_KEY_LENGTH + 1)),
                   ("--sensor", "key\udfff")]
        for option, value in invalid:
            for mode in (["--once"], ["--scan"], ["--record", "must-not-be-created.jsonl"],
                         ["--replay", "must-not-be-opened.jsonl", "--summary"],
                         ["--replay", "must-not-be-opened.jsonl", "--export-csv", "must-not-be-created.csv"]):
                with self.subTest(option=option, value_length=len(value), mode=mode), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), patch(
                    "hwinfo_term.cli.read_snapshot"
                ) as read, patch("hwinfo_term.cli.load_config") as load, patch(
                    "hwinfo_term.cli.inspect_session"
                ) as inspect, patch("hwinfo_term.cli.capture_session") as capture, patch(
                    "hwinfo_term.cli.export_csv"
                ) as export, self.assertRaises(SystemExit) as caught:
                    main([*mode, option, value])
                self.assertEqual(caught.exception.code, 2)
                for operation in (read, load, inspect, capture, export):
                    operation.assert_not_called()

    def test_empty_filter_remains_the_explicit_all_readings_selection(self):
        self.assertEqual(build_parser().parse_args(["--demo", "--once", "--filter", ""]).filter, "")

    def test_scan_preserves_complete_distinguishable_keys_for_exact_selection(self):
        keys = ["k" * 127 + suffix for suffix in ("A", "\U0001f680")]
        readings = {key: Reading(key, 1, 0, index, "CPU", "Temperature", "C", "temperature",
                                  float(index), None, None, None)
                    for index, key in enumerate(keys)}
        snapshot = Snapshot(1, readings)
        with tempfile.TemporaryDirectory() as directory:
            recording = Path(directory) / "long-keys.jsonl"
            capture_session(recording, lambda: snapshot, samples=1)
            for source in ([], ["--replay", str(recording)]):
                with self.subTest(source=source), patch("hwinfo_term.cli.read_snapshot", return_value=snapshot):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(main([*source, "--scan"]), 0)
                    rows = [line for line in output.getvalue().splitlines() if line.startswith("k")]
                    self.assertEqual([row.split()[0] for row in rows], keys)
                    selected = io.StringIO()
                    with redirect_stdout(selected):
                        self.assertEqual(main([*source, "--once", "--json", "--sensor", keys[-1]]), 0)
                    self.assertEqual([row["key"] for row in json.loads(selected.getvalue())["readings"]], [keys[-1]])

    def test_explicit_empty_startup_filter_clears_saved_query_but_omission_preserves_it(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            saved = dict(DEFAULT_CONFIG, filter_text="sensor:never-matches")
            save_config(state, saved)
            original = (state / "config.json").read_bytes()
            for options, expected in (([], saved["filter_text"]), (["--filter", ""], ""),
                                      (["--filter", "kind:temperature"], "kind:temperature")):
                with self.subTest(options=options), patch("hwinfo_term.cli.TUIApp") as app, \
                        patch("hwinfo_term.cli.sys.stdin.isatty", return_value=True), \
                        patch("hwinfo_term.cli.sys.stdout.isatty", return_value=True):
                    app.return_value.run.return_value = 0
                    self.assertEqual(main(["--demo", "--state-dir", directory, *options]), 0)
                    self.assertEqual(app.call_args.kwargs["config"]["filter_text"], expected)
            self.assertEqual((state / "config.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
