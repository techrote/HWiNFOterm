"""Qualify recorded-state transitions against a batch event-prefix oracle."""

import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("qualify_session_semantics", ROOT / "scripts/qualify_session_semantics.py")
campaign = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(campaign)


class RecordedSemanticsTests(unittest.TestCase):
    def test_replay_and_summary_match_the_event_prefix_oracle(self):
        for seed in (0, 1, 20261208):
            with self.subTest(seed=seed):
                result = campaign.qualify(cases=20, ticks=30, seed=seed)
                self.assertEqual(result["result"], "pass", result["failures"])
                self.assertGreater(result["updates_compared"], 600)
                self.assertGreater(result["histories_compared"], 0)


if __name__ == "__main__":
    unittest.main()
