"""The shared query language is independent of UI state and provider mode."""

import unittest
from dataclasses import replace

from hwinfo_term.model import demo_snapshot
from hwinfo_term.queries import MAX_QUERY_LENGTH, compile_query, matches_reading


class QueryTests(unittest.TestCase):
    def test_compiled_and_direct_queries_share_semantics(self):
        reading = demo_snapshot(1).readings["demo:gpu_temp"]
        for text, expected in (
            ("", True), ("gpu TEMPERATURE", True), ("sensor:cpu", False),
            ("kind:temperature -sensor:cpu", True), ("unit:°c", True),
            ('label:"gpu temperature"', True), ('"gpu gpu"', False),
            ("key:demo:gpu_temp", True), ("demo:gpu_temp", True),
            ("-kind:temperature", False), ('"unclosed', False),
        ):
            with self.subTest(query=text):
                self.assertEqual(matches_reading(reading, text), expected)
                self.assertEqual(matches_reading(reading, compile_query(text)), expected)

    def test_unicode_casefold_and_literal_unknown_prefix(self):
        reading = replace(demo_snapshot(1).readings["demo:cpu_temp"], sensor="Straße", label="X:Y 温度")
        self.assertTrue(matches_reading(reading, "STRASSE 温度"))
        self.assertTrue(matches_reading(reading, "x:y"))
        self.assertFalse(matches_reading(reading, "sensor:x:y"))

    def test_repeated_terms_keep_first_order_and_matching_semantics(self):
        query = 'GPU gpu label:"GPU Temperature" label:"gpu temperature" -sensor:cpu -sensor:CPU'
        expected = compile_query('gpu label:"gpu temperature" -sensor:cpu')
        self.assertEqual(compile_query(query), expected)
        for reading in demo_snapshot(1).readings.values():
            with self.subTest(reading=reading.key):
                self.assertEqual(matches_reading(reading, query), matches_reading(reading, expected))

    def test_fields_and_exclusions_are_distinct_even_for_identical_text(self):
        self.assertEqual(len(compile_query('cpu sensor:cpu -cpu -sensor:cpu')), 4)
        for reading in demo_snapshot(1).readings.values():
            self.assertFalse(matches_reading(reading, 'cpu -cpu cpu -cpu'))

    def test_maximum_length_repeated_query_needs_only_one_match_per_reading(self):
        query = ('a ' * (MAX_QUERY_LENGTH // 2)).strip()
        self.assertGreater(len(query), 4000)
        terms = compile_query(query)
        self.assertEqual(len(terms), 1)
        reading = replace(demo_snapshot(1).readings['demo:cpu_temp'], label='A reading')
        self.assertTrue(matches_reading(reading, terms))


if __name__ == "__main__":
    unittest.main()
