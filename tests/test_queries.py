"""The shared query language is independent of UI state and provider mode."""

import unittest
from dataclasses import replace

from hwinfo_term.model import demo_snapshot
from hwinfo_term.queries import compile_query, matches_reading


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


if __name__ == "__main__":
    unittest.main()
