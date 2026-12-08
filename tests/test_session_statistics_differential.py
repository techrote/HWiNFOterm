"""Independent bounded numerical oracle included in normal qualification."""

import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("qualify_session_statistics", ROOT / "scripts/qualify_session_statistics.py")
campaign = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(campaign)


class SessionStatisticsDifferentialTests(unittest.TestCase):
    def test_recorded_statistics_match_independent_interval_integration(self):
        for seed in (0, 1, 20261208):
            with self.subTest(seed=seed):
                report = campaign.qualify(cases=50, ticks=40, seed=seed)
                self.assertEqual(report["result"], "pass")
                self.assertEqual(report["cases"], 50)
                self.assertGreater(report["events"], 0)
                self.assertGreater(report["series_compared"], 0)


if __name__ == "__main__":
    unittest.main()
