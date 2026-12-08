"""Portable checks of the generated native driver; execution is a Windows gate."""

import ast
import ctypes as ct
import importlib.util
import inspect
import math
import os
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("native_load_qualification", ROOT / "scripts/soak_windows_console.py")
load = importlib.util.module_from_spec(spec)
spec.loader.exec_module(load)


class NativeLoadHarnessTests(unittest.TestCase):
    def test_native_memory_counter_layout_uses_fixed_dwords_and_pointer_sized_counters(self):
        pointer_bytes = ct.sizeof(ct.c_size_t)
        self.assertEqual(load.ProcessMemoryCounters.cb.offset, 0)
        self.assertEqual(load.ProcessMemoryCounters.PageFaultCount.offset, 4)
        self.assertEqual(load.ProcessMemoryCounters.PeakWorkingSetSize.offset, 8)
        self.assertEqual(load.ProcessMemoryCounters.PrivateUsage.offset, 8 + 8 * pointer_bytes)
        self.assertEqual(ct.sizeof(load.ProcessMemoryCounters), 8 + 9 * pointer_bytes)

    def test_generated_worker_is_self_contained_and_syntactically_valid(self):
        source = inspect.getsource(load._worker)
        paths = ["C:\\Temp\\owner's & temperature 温度🔥\\app.pyz", "state", "progress.json", "result.json"]
        ast.parse(source + "\n_worker(" + ", ".join(repr(path) for path in paths) + ", 1000)\n")

    def test_workload_bounds_fail_before_platform_or_file_access(self):
        for seconds in (True, None, "60", -1, 0, 4.9, 7200.1, math.inf, math.nan, 10**400):
            with self.subTest(seconds_type=type(seconds).__name__), self.assertRaises(ValueError):
                load.qualify(Path("must-not-open.pyz"), seconds=seconds)
        for sensors in (True, None, "1000", 3, 10_001, 1000.0):
            with self.subTest(sensors=sensors), self.assertRaises(ValueError):
                load.qualify(Path("must-not-open.pyz"), sensors=sensors)
        load._validate_options(5, 4)
        load._validate_options(7200, 10_000)

    @unittest.skipIf(os.name == "nt", "non-Windows rejection contract")
    def test_other_platforms_do_not_claim_native_execution(self):
        with self.assertRaisesRegex(ValueError, "requires Windows"):
            load.qualify(Path("must-not-open.pyz"))


if __name__ == "__main__":
    unittest.main()
