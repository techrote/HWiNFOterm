"""Saved queries retain their meaning across long valid labels and identities."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config, normalize, save_config
from hwinfo_term.hwinfo import MAX_READING_KEY_LENGTH, Reading
from hwinfo_term.queries import MAX_QUERY_LENGTH, compile_query, matches_reading


class QueryPersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-query-state-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.reading = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 50.0, None, None, None)

    def matches(self, rows, query):
        terms = compile_query(query)
        return [reading.key for reading in rows if matches_reading(reading, terms)]

    def roundtrip(self, query):
        config = deepcopy(DEFAULT_CONFIG)
        config["filter_text"] = query
        save_config(self.directory, config)
        restored, warning = load_config(self.directory)
        self.assertIsNone(warning)
        self.assertEqual(restored["filter_text"], query)
        # A second save also exercises the validated-backup path.
        save_config(self.directory, restored)
        again, warning = load_config(self.directory)
        self.assertIsNone(warning)
        self.assertEqual(again["filter_text"], query)
        return again["filter_text"]

    def test_native_length_labels_keep_their_distinguishing_suffix_after_restart(self):
        prefix = "x" * 127
        rows = [replace(self.reading, key=suffix, label=prefix + suffix) for suffix in ("A", "B")]
        query = "label:" + rows[1].label
        self.assertEqual(len(rows[1].label.encode("utf-8")), 128)
        self.assertGreater(len(query), 128)
        self.assertEqual(self.matches(rows, query), ["B"])
        self.assertEqual(self.matches(rows, self.roundtrip(query)), ["B"])

    def test_quoted_long_phrase_keeps_its_closing_quote_and_matching_semantics(self):
        prefix = "CPU sensor " + "x" * (127 - len("CPU sensor "))
        rows = [replace(self.reading, key=suffix, label=prefix + suffix) for suffix in ("A", "B")]
        query = f'label:"{rows[1].label}"'
        self.assertGreater(len(query), 128)
        self.assertEqual(self.matches(rows, query), ["B"])
        self.assertEqual(self.matches(rows, self.roundtrip(query)), ["B"])

    def test_full_imported_key_queries_do_not_broaden_to_a_shared_prefix(self):
        prefix = "x" * (MAX_READING_KEY_LENGTH - 1)
        rows = [replace(self.reading, key=prefix + suffix) for suffix in ("A", "B")]
        for query in ("key:" + rows[1].key, f'key:"{rows[1].key}"'):
            with self.subTest(query_length=len(query)):
                self.assertEqual(self.matches(rows, query), [rows[1].key])
                self.assertEqual(self.matches(rows, self.roundtrip(query)), [rows[1].key])

    def test_exact_query_bound_roundtrips_without_silent_shortening(self):
        query = "a" * MAX_QUERY_LENGTH
        rows = [replace(self.reading, key="match", label=query),
                replace(self.reading, key="other", label="a" * (MAX_QUERY_LENGTH - 1) + "b")]
        self.assertEqual(self.matches(rows, self.roundtrip(query)), ["match"])

    def test_oversized_or_wrong_type_saved_queries_warn_instead_of_applying_a_prefix(self):
        for value in ("a" * (MAX_QUERY_LENGTH + 1), None, False, ["temperature"], {"label": "temperature"},
                      "label:\ud800", "key:\udfff", "\ud83d\udd25"):
            with self.subTest(kind=type(value).__name__):
                config, warning = normalize({"version": 1, "filter_text": value})
                self.assertEqual(config.get("filter_text", ""), "")
                self.assertIn("filter_text", warning)
                self.assertIn(str(MAX_QUERY_LENGTH), warning)

    def test_valid_unicode_and_non_bmp_queries_remain_lossless(self):
        query = 'sensor:"温度🔥" -label:"電圧⚡"'
        self.assertEqual(self.roundtrip(query), query)
        rows = [replace(self.reading, key="match", sensor="温度🔥", label="CPU"),
                replace(self.reading, key="excluded", sensor="温度🔥", label="電圧⚡")]
        self.assertEqual(self.matches(rows, query), ["match"])

    def test_absent_and_empty_queries_remain_valid_unfiltered_settings(self):
        config, warning = normalize({"version": 1})
        self.assertIsNone(warning)
        self.assertEqual(config.get("filter_text", ""), "")
        self.assertEqual(self.roundtrip(""), "")


if __name__ == "__main__":
    unittest.main()
