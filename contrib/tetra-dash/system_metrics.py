"""Small, read-only Linux host sampler; no subprocesses or optional packages."""
import os
import shutil
import time
from pathlib import Path


class SystemMetrics:
    def __init__(self, proc_root="/proc", disk_path="/"):
        self.proc = Path(proc_root)
        self.disk_path = disk_path
        self.previous_cpu = None

    def collect(self):
        result = {"sampled_at": time.time(), "cpu_count": os.cpu_count(),
                  "cpu_percent": None, "load_1m": None, "uptime": None,
                  "mem_total": None, "mem_used": None,
                  "disk_total": None, "disk_used": None}
        try:
            # guest / guest_nice are already included in user / nice.
            fields = (self.proc / "stat").read_text().splitlines()[0].split()
            if fields[0] != "cpu" or len(fields) < 5:
                raise ValueError("missing aggregate CPU counters")
            counters = [int(v) for v in fields[1:9]]
            total = sum(counters)
            idle = counters[3] + (counters[4] if len(counters) > 4 else 0)
            if self.previous_cpu:
                dt, di = total - self.previous_cpu[0], idle - self.previous_cpu[1]
                if dt > 0 and 0 <= di <= dt:
                    result["cpu_percent"] = round(100 * (dt - di) / dt, 1)
            self.previous_cpu = (total, idle)
        except (OSError, ValueError, IndexError):
            self.previous_cpu = None
        try:
            result["load_1m"] = float((self.proc / "loadavg").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
        try:
            result["uptime"] = float((self.proc / "uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
        try:
            mem = {}
            for line in (self.proc / "meminfo").read_text().splitlines():
                key, value = line.split(":", 1)
                mem[key] = int(value.split()[0]) * 1024
            total = mem["MemTotal"]
            available = mem.get("MemAvailable")
            if available is None:
                available = sum(mem.get(k, 0) for k in ("MemFree", "Buffers", "Cached", "SReclaimable")) - mem.get("Shmem", 0)
            if total > 0:
                result.update(mem_total=total, mem_used=max(0, min(total, total - available)))
        except (OSError, ValueError, IndexError, KeyError):
            pass
        try:
            disk = shutil.disk_usage(self.disk_path)
            result.update(disk_total=disk.total, disk_used=disk.used)
        except OSError:
            pass
        return result
