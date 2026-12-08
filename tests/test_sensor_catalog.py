"""Catalog search, sorting, selection and persisted-filter behavior."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG, normalize
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


class SensorCatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        snapshot = demo_snapshot(1)
        snapshot.readings["demo:offline"] = replace(snapshot.readings["demo:cpu_temp"], key="demo:offline", label="Missing Temperature", value=None)
        self.app.store.ingest(snapshot)
        self.records, _ = self.app.store.snapshot()
        self.app.view = "sensors"

    def keys(self):
        return [row.reading.key for row in self.app._ordered_records(self.records)]

    def test_search_matches_terms_across_fields_and_excludes_terms(self):
        self.app.filter_text = 'cpu kind:usage -unit:rpm'
        self.assertEqual(self.keys(), ["demo:cpu_load"])
        self.app.filter_text = 'sensor:gpu "core load"'
        self.assertEqual(self.keys(), ["demo:gpu_load"])
        self.app.filter_text = 'key:cpu_temp'
        self.assertEqual(self.keys(), ["demo:cpu_temp"])
        self.app.filter_text = 'unit:°c -label:missing'
        self.assertEqual(set(self.keys()), {"demo:cpu_temp", "demo:gpu_temp"})

    def test_search_is_case_insensitive_and_quoted_phrase_is_contiguous(self):
        self.app.filter_text = '"TOTAL CPU"'
        self.assertEqual(self.keys(), ["demo:cpu_load"])
        self.app.filter_text = '"CPU TOTAL"'
        self.assertEqual(self.keys(), [])
        self.app.filter_text = 'CPU TOTAL'
        self.assertEqual(self.keys(), ["demo:cpu_load"])

    def test_incomplete_search_quote_does_not_crash(self):
        self.app.filter_text = '"CPU'
        self.assertEqual(self.keys(), [])

    def test_gpu_core_and_gpu_memory_are_not_cpu_sensors(self):
        self.assertEqual(self.app._category(self.records["demo:gpu_load"]), "GPU")
        gpu_memory = replace(self.records["demo:gpu_load"], reading=replace(self.records["demo:gpu_load"].reading, label="GPU Memory Clock"))
        self.assertEqual(self.app._category(gpu_memory), "GPU")
        self.assertEqual(self.app._category(self.records["demo:fan"]), "Cooling")

    def test_kind_pinned_and_quality_filters_compose(self):
        self.app.config.update(sensor_kind="temperature", sensor_pinned_only=True, pinned=["demo:cpu_temp", "demo:offline", "demo:fan"])
        self.assertEqual(set(self.keys()), {"demo:cpu_temp", "demo:offline"})
        self.app.config["sensor_quality"] = "available"
        self.assertEqual(self.keys(), ["demo:cpu_temp"])
        self.app.config["sensor_quality"] = "problems"
        self.assertEqual(self.keys(), ["demo:offline"])

    def test_value_sort_groups_units_then_orders_values_with_missing_last(self):
        self.app.config["sensor_sort"] = "value"
        template = self.records["demo:cpu_temp"]
        values = [("a", "V", 12.0), ("b", "%", 99.0), ("c", "V", 1.2), ("d", "V", None), ("e", "%", 5.0)]
        records = {
            key: replace(template, reading=replace(template.reading, key=key, unit=unit, value=value), value=value)
            for key, unit, value in values
        }
        self.assertEqual([row.reading.key for row in self.app._ordered_records(records)], ["b", "e", "a", "c", "d"])

    def test_filter_change_reselects_visible_reading_and_clear_restores_catalog(self):
        self.app.selected_sensor = "demo:cpu_temp"
        self.app.filter_text = "GPU"
        self.app._catalog_changed()
        self.assertIn(self.app.selected_sensor, {"demo:gpu_temp", "demo:gpu_load"})
        self.app.config.update(sensor_kind="temperature", sensor_pinned_only=True, sensor_quality="problems")
        self.app._dispatch("sensor.filter_clear")
        self.assertEqual(len(self.keys()), 7)
        self.assertEqual(self.app.filter_text, "")
        self.assertEqual(self.app.config["sensor_sort"], "category")

    def test_catalog_shortcuts_are_scoped_and_pointer_controls_fit_40_columns(self):
        for text, field in (("s", "sensor_sort"), ("k", "sensor_kind"), ("o", "sensor_pinned_only"), ("l", "sensor_quality")):
            before = self.app.config[field]
            self.app._handle_event(Event("text", text=text))
            self.assertNotEqual(self.app.config[field], before)
        self.app._dispatch("sensor.filter_clear")
        self.app.config["sensor_sort"] = "category"
        self.app.hits = []
        self.app._draw_sensors_page(Canvas(40, 16), 40, 16, self.records)
        commands = {hit.payload for hit in self.app.hits if hit.action == "command"}
        self.assertTrue({"sensor.sort_next", "sensor.kind_next", "sensor.pinned_only", "sensor.quality_next"} <= commands)
        self.assertTrue(all(hit.x >= 0 and hit.x + hit.width <= 40 for hit in self.app.hits))
        self.app.view = "history"
        self.app._handle_event(Event("text", text="k"))
        self.assertEqual(self.app.config["sensor_kind"], "all")

    def test_card_autocomplete_uses_same_terms_but_not_catalog_filters(self):
        self.app.config.update(sensor_kind="fan", sensor_pinned_only=True)
        self.app.overlay_query = "GPU kind:usage"
        self.assertEqual([row.reading.key for row in self.app._card_candidates(self.records)], ["demo:gpu_load"])

    def test_headers_align_with_visible_row_columns_at_minimum_normal_and_wide_sizes(self):
        original = self.records['demo:cpu_temp']
        record = replace(original, reading=replace(original.reading, sensor='Device', label='Measurement', unit='V', value=63.25), value=63.25)
        for width in (40, 50, 51, 100, 200):
            with self.subTest(width=width):
                canvas = Canvas(width, 10)
                self.app._draw_sensors_page(canvas, width, 10, {record.reading.key: record})
                header = ''.join(cell.char for cell in canvas.cells[6])
                row = ''.join(cell.char for cell in canvas.cells[7])
                self.assertEqual(header.index('VALUE'), row.index(self.app._current_value(record)))
                if 'Device' in row:
                    self.assertEqual(header.index('SENSOR'), row.index('Device'))
                    self.assertEqual(header.index('STATE'), row.index('GOOD'))
                else:
                    self.assertNotIn('SENSOR', header)
                    self.assertNotIn('STATE', header)

    def test_filter_configuration_roundtrips_and_malformed_values_fall_back(self):
        config, error = normalize(dict(DEFAULT_CONFIG, sensor_sort="value", sensor_kind="temperature", sensor_quality="problems", sensor_pinned_only=True))
        self.assertIsNone(error)
        self.assertEqual((config["sensor_sort"], config["sensor_kind"], config["sensor_quality"], config["sensor_pinned_only"]), ("value", "temperature", "problems", True))
        config, _ = normalize(dict(DEFAULT_CONFIG, sensor_sort=[], sensor_kind={}, sensor_quality=12, sensor_pinned_only="yes"))
        self.assertEqual((config["sensor_sort"], config["sensor_kind"], config["sensor_quality"], config["sensor_pinned_only"]), ("category", "all", "all", False))


if __name__ == "__main__":
    unittest.main()
