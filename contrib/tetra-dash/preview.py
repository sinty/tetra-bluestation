#!/usr/bin/env python3
"""Loopback-only UI preview. No station imports, sockets, or control commands."""
import argparse
import json
import math
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
START = time.time()
ASSETS = {"/": ("dash.html", "text/html"), "/dash.css": ("dash.css", "text/css"),
          "/dash.js": ("dash.js", "text/javascript")}


def demo_snapshot():
    now = time.time()
    phase = (now - START) % 65
    call_start = now - phase - 14
    callsigns = {"2501206": "R2BMP", "2503492": "RY3ACK", "2501001": "DEMO1",
                 "2501002": "DEMO2", "2501003": "DEMO3"}
    calls = []
    for i in range(12):
        src = [2503492, 2501206, 2501001, 2501002, 2501206, 2501003][i % 6]
        network = i % 3 != 1
        ts = call_start - i * 91
        live = i == 0 and phase < 35
        duration = 11 + (i * 7) % 54
        q = "live" if live else "sent" if not network else "warn" if i == 5 else "ok"
        calls.append({"ts": ts, "end": None if live else ts + (49 if i == 0 else duration),
                      "src": src, "dst": 2501206, "dir": "из сети" if network else "в сеть",
                      "q": q, "frames": duration * 18, "jitter_ms": 24.5 if i == 5 else 3.2 + i % 5,
                      "underruns": 1 if i == 5 else 0, "drops": 0})
    temps = [{"ts": now - (89-i)*30, "rf": 45.1 + math.sin(i/7)*1.2 + math.sin(i/2)*.2,
              "soc": 61.4 + math.sin(i/11)*1.6} for i in range(90)]
    host = [{"ts": p["ts"], "cpu": 48.5 + math.sin(i/8)*2, "fan": 1, "fan_max": 4}
            for i, p in enumerate(temps)]
    events = [{"ts": now-15, "kind": "call", "source": "журнал", "text": "Групповой вызов RY3ACK → 2501206 · из сети"},
              {"ts": now-130, "kind": "mm", "source": "телеметрия", "text": "RY3ACK · 2503492 зарегистрирована, группа 2501206"},
              {"ts": now-180, "kind": "mm", "source": "телеметрия", "text": "R2BMP · 2501206 зарегистрирована, группа 2501206"},
              {"ts": now-210, "kind": "backhaul", "source": "журнал", "text": "Brew: подключён"},
              {"ts": now-230, "kind": "control", "source": "сервис", "text": "Станция активна. Демонстрационные данные."}]
    return {"type": "snapshot", "demo": True, "station": "active", "station_wanted": True,
            "station_busy": "", "telemetry_link": True, "control_link": True, "backhaul": "подключён",
            "host_name": "tetra-bs-demo", "dl_freq": "439.000", "ul_freq": "431.000",
            "sds_source": 2501206, "callsign_cache": 128, "callsigns": callsigns,
            "uptime": now-START+5700, "tx_misses": 0,
            "system": {"cpu_percent": round(17.4+math.sin(phase/8)*2, 1), "cpu_count": 4,
                       "load_1m": .62, "mem_total": 4*1024**3, "mem_used": 874*1024**2,
                       "disk_total": 29*1024**3, "disk_used": 5.2*1024**3, "uptime": 197820+now-START},
            "subscribers": [{"issi": n, "call": callsigns[str(n)], "groups": [2501206], "since": now-3600-i*320}
                            for i, n in enumerate([2501206,2503492])],
            "calls": calls, "events": events, "temps": temps, "temp_now": temps[-1],
            "host_temps": host, "host_now": host[-1],
            "net_quality": {"calls": 34, "bad": 0, "warn": 1, "jitter_max": 24.5}}


class PreviewHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/demo.json":
            body, mime = json.dumps(demo_snapshot(), ensure_ascii=False).encode(), "application/json"
        elif path in ASSETS:
            name, mime = ASSETS[path]
            body = (ROOT / name).read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), PreviewHandler) as server:
        print(f"TETRA preview: http://127.0.0.1:{server.server_port}/?demo=1", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
