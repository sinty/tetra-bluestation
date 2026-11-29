import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from system_metrics import SystemMetrics


class SystemMetricsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sampler = SystemMetrics(self.root, self.root)

    def write(self, name, text):
        (self.root / name).write_text(text)

    def test_cpu_delta_excludes_guest_and_counts_iowait_as_idle(self):
        self.write("stat", "cpu 100 20 30 400 50 0 0 0 80 10\n")
        self.assertIsNone(self.sampler.collect()["cpu_percent"])
        self.write("stat", "cpu 130 20 40 440 70 0 0 0 100 10\n")
        self.assertEqual(self.sampler.collect()["cpu_percent"], 40.0)

    def test_memory_uses_available_including_reclaimable_cache(self):
        self.write("meminfo", "MemTotal: 4096 kB\nMemFree: 256 kB\nMemAvailable: 3072 kB\n")
        data = self.sampler.collect()
        self.assertEqual(data["mem_total"], 4096 * 1024)
        self.assertEqual(data["mem_used"], 1024 * 1024)

    def test_missing_sensors_do_not_invent_zero_values(self):
        data = self.sampler.collect()
        for key in ("cpu_percent", "mem_total", "mem_used", "uptime", "load_1m"):
            self.assertIsNone(data[key], key)

    def test_reset_cpu_counters_require_a_new_baseline(self):
        self.write("stat", "cpu 100 0 50 800 0\n")
        self.sampler.collect()
        self.write("stat", "cpu 10 0 5 80 0\n")
        self.assertIsNone(self.sampler.collect()["cpu_percent"])
        self.write("stat", "cpu 20 0 5 90 0\n")
        self.assertEqual(self.sampler.collect()["cpu_percent"], 50.0)

    def test_failed_read_clears_old_measurements(self):
        self.write("meminfo", "MemTotal: 4096 kB\nMemAvailable: 3072 kB\n")
        self.assertIsNotNone(self.sampler.collect()["mem_total"])
        self.write("meminfo", "unavailable")
        self.assertIsNone(self.sampler.collect()["mem_total"])

    def test_disk_failure_keeps_other_metrics(self):
        self.write("uptime", "1234.5 100\n")
        self.write("loadavg", "0.45 0.5 0.6 1/100 123\n")
        with patch("system_metrics.shutil.disk_usage", side_effect=OSError):
            data = self.sampler.collect()
        self.assertEqual(data["uptime"], 1234.5)
        self.assertEqual(data["load_1m"], 0.45)
        self.assertIsNone(data["disk_total"])


if __name__ == "__main__":
    unittest.main()
