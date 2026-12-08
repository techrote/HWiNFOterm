"""Valid imported reading identities survive every persisted assignment slot."""

import tempfile
import unittest
from pathlib import Path

from hwinfo_term.config import load_config, normalize, save_config


def assignments(key):
    return {
        "version": 1,
        "pinned": [key], "excluded_metrics": [key], "history_keys": [key],
        "cards_keys": [key, key], "selected_sensor": key,
        "history_stats_widths": {key: 13}, "history_chart_rows": {key: 6},
        "history_chart_styles": {key: "point"},
        "history_groups": [{"name": "Recorded sensors", "metrics": [key]}],
        "watches": [{"id": "watch-1", "sensor": key, "above": 85, "below": 70, "duration": 2}],
        "events": [{"watch": "watch-1", "sensor": key, "value": 90, "state": "active"}],
    }


class SensorIdentityPersistenceTests(unittest.TestCase):
    def test_valid_long_and_unicode_keys_survive_normalization_and_disk_reload(self):
        for key in ("r" * 65, "r" * 128, "温" * 128):
            with self.subTest(length=len(key), unicode=not key.isascii()), tempfile.TemporaryDirectory() as directory:
                config, error = normalize(assignments(key))
                self.assertIsNone(error)
                for field in ("pinned", "excluded_metrics", "history_keys"):
                    self.assertEqual(config[field], [key], field)
                self.assertEqual(config["cards_keys"], [key, key])
                self.assertEqual(config["selected_sensor"], key)
                self.assertEqual(config["history_stats_widths"], {key: 13})
                self.assertEqual(config["history_chart_rows"], {key: 6})
                self.assertEqual(config["history_chart_styles"], {key: "point"})
                self.assertEqual(config["history_groups"][0]["metrics"], [key])
                self.assertEqual(config["watches"][0]["sensor"], key)
                self.assertEqual(config["events"][0]["sensor"], key)
                save_config(Path(directory), config)
                restored, error = load_config(Path(directory))
                self.assertIsNone(error)
                self.assertEqual(restored, config)

    def test_invalid_long_identity_is_rejected_instead_of_becoming_another_sensor(self):
        key = "r" * 129
        config, _ = normalize(assignments(key))
        for field in ("pinned", "excluded_metrics", "history_keys", "cards_keys", "watches", "events"):
            self.assertEqual(config[field], [], field)
        self.assertNotIn("selected_sensor", config)
        for field in ("history_stats_widths", "history_chart_rows", "history_chart_styles"):
            self.assertEqual(config[field], {}, field)
        self.assertEqual(config["history_groups"][0]["metrics"], [])

    def test_sensor_identity_limit_does_not_expand_watch_ids_or_group_labels(self):
        raw = assignments("r" * 128)
        raw["watches"][0]["id"] = "w" * 80
        raw["events"][0]["watch"] = "w" * 80
        raw["history_groups"][0]["name"] = "g" * 80
        config, _ = normalize(raw)
        self.assertEqual(config["watches"][0]["id"], "w" * 64)
        self.assertEqual(config["events"][0]["watch"], "w" * 64)
        self.assertEqual(config["history_groups"][0]["name"], "g" * 32)

    def test_events_without_sensor_metadata_remain_readable_without_identity_coercion(self):
        raw = {"version": 1, "events": [{"value": 90}, {"sensor": True, "value": 90}]}
        config, _ = normalize(raw)
        self.assertEqual(len(config["events"]), 1)
        self.assertEqual(config["events"][0]["sensor"], "")


if __name__ == "__main__":
    unittest.main()
