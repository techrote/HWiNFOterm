import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from hwinfo_term.cli import build_parser, main
from hwinfo_term.hwinfo import MAX_READING_KEY_LENGTH
from hwinfo_term.queries import MAX_QUERY_LENGTH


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


if __name__ == "__main__":
    unittest.main()
