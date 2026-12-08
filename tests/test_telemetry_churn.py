"""The large-catalogue qualification also has a cheap bounded CI witness."""

import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("qualify_telemetry_churn", ROOT / "scripts/qualify_telemetry.py")
campaign = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(campaign)


class CatalogueChurnTests(unittest.TestCase):
    def test_retention_bounds_survive_identity_churn_stall_and_recovery(self):
        result = campaign.churn_campaign([8, 32], rounds=24, history_budget=128, retired_limit=4)
        self.assertEqual(result["result"], "pass")
        for row in result["rows"]:
            self.assertLessEqual(row["maximum_retained_samples"], 128)
            self.assertEqual(row["maximum_retired_records"], 4)
            self.assertEqual(row["final_retired_records"], 0)
            self.assertEqual(row["clock_resets"], 1)

    def test_status_only_consumers_survive_the_same_catalogue_churn(self):
        result = campaign.churn_campaign([8], rounds=24, history_budget=0, retired_limit=0)
        row = result["rows"][0]
        self.assertEqual(row["maximum_retained_samples"], 0)
        self.assertEqual(row["maximum_retired_records"], 0)
        self.assertEqual(row["maximum_records"], 8)
        self.assertGreater(row["accepted_observations"], 24)


if __name__ == "__main__":
    unittest.main()
