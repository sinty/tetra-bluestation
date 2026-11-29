"""Dashboard-only deployment transaction, invoked over the configured SSH alias.

No radio commands, BS restarts, unit edits, or configuration writes.
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TARGET = Path("/home/claude/tetra-dash")
RELEASES = Path("/home/claude/tetra-dash-releases")
PYTHON = "/home/claude/tetra-dash-venv/bin/python"
FILES = ("dash.css", "dash.js", "system_metrics.py", "tetra_dash.py", "dash.html")
TESTS = ("test_system_metrics.py", "test_dashboard.py")
CONFIG = Path("/etc/tetra-lab.conf")
BS_CONFIG = Path("/home/claude/src/tetra-bluestation/hamcell.toml")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def command(*args):
    return subprocess.check_output(args, stderr=subprocess.PIPE, timeout=30).decode().strip()


def service(name):
    data = command("systemctl", "show", name, "--property=ActiveState,MainPID,ExecMainStartTimestampMonotonic,NRestarts,ExecStart")
    return dict(line.split("=", 1) for line in data.splitlines() if "=" in line)


def config():
    conf = {}
    for raw in CONFIG.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        parts = shlex.split(value, comments=True)
        conf[key.strip()] = parts[0] if parts else ""
    return conf


def authorization(conf):
    if not conf.get("DASH_PASSWORD"):
        return {}
    token = base64.b64encode((conf.get("DASH_USER", "") + ":" + conf["DASH_PASSWORD"]).encode()).decode()
    return {"Authorization": "Basic " + token}


async def snapshot_async():
    from websockets.asyncio.client import connect
    conf = config()
    url = "ws://127.0.0.1:" + conf.get("DASH_HTTP_PORT", "8088") + "/ws"
    async with connect(url, additional_headers=authorization(conf), open_timeout=3, close_timeout=1) as ws:
        data = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if data.get("type") != "snapshot":
            raise RuntimeError("Expected a dashboard snapshot")
        return data


def snapshot():
    return asyncio.run(snapshot_async())


def summarized(data):
    return {key: data.get(key) for key in (
        "station", "backhaul", "telemetry_link", "control_link", "host_name",
        "dl_freq", "ul_freq", "tx_misses", "subscribers", "temp_now", "host_now", "system")}


def inspect():
    bs = service("bluestation-bs.service")
    pid = bs["MainPID"]
    return {"captured_at": time.time(), "station_service": bs,
            "station_binary_sha256": digest(Path("/proc") / pid / "exe"),
            "station_config_sha256": digest(BS_CONFIG), "dashboard_config_sha256": digest(CONFIG),
            "panel_service": service("tetra-dash.service"),
            "files": {name: digest(TARGET / name) for name in FILES},
            "dashboard": summarized(snapshot())}


def assert_station_unchanged(before, after):
    for key in ("station_binary_sha256", "station_config_sha256", "dashboard_config_sha256"):
        if after[key] != before[key]:
            raise RuntimeError("Protected state changed: " + key)
    for key in ("MainPID", "ExecMainStartTimestampMonotonic", "ExecStart"):
        if before["station_service"][key] != after["station_service"][key]:
            raise RuntimeError("Base station process changed: " + key)
    if after["station_service"]["ActiveState"] != "active":
        raise RuntimeError("Base station isn't active")


def health(before, expected, require_metrics=True):
    conf = config()
    port = conf.get("DASH_HTTP_PORT", "8088")
    auth = authorization(conf)
    results = {}
    for name, route, mime in (("dash.html", "/", "text/html"), ("dash.css", "/dash.css", "text/css"), ("dash.js", "/dash.js", "text/javascript")):
        with urlopen(Request("http://127.0.0.1:" + port + route, headers=auth), timeout=4) as response:
            body = response.read()
            if not response.headers.get("Content-Type", "").startswith(mime):
                raise RuntimeError("Incorrect MIME type: " + route)
            if hashlib.sha256(body).hexdigest() != expected[name]:
                raise RuntimeError("HTTP resource differs from candidate: " + route)
            results[route] = response.status
    if auth:
        for route in ("/", "/dash.css", "/dash.js"):
            try:
                urlopen("http://127.0.0.1:" + port + route, timeout=4).close()
            except HTTPError as error:
                if error.code != 401:
                    raise
            else:
                raise RuntimeError("Unauthenticated resource is accessible: " + route)
        results["unauthenticated"] = 401
    after = inspect()
    assert_station_unchanged(before, after)
    data = after["dashboard"]
    for key in ("telemetry_link", "control_link"):
        if before["dashboard"].get(key) and not data.get(key):
            raise RuntimeError("Dashboard hasn't reconnected: " + key)
    if before["dashboard"].get("backhaul") == "подключён" and data.get("backhaul") != "подключён":
        raise RuntimeError("Brew connection unavailable")
    old_issis = {r["issi"] for r in before["dashboard"].get("subscribers") or []}
    new_issis = {r["issi"] for r in data.get("subscribers") or []}
    if not old_issis.issubset(new_issis):
        raise RuntimeError("Subscriber replay is incomplete")
    if require_metrics and data.get("system", {}).get("cpu_percent") is None:
        raise RuntimeError("Waiting for the second host sample")
    after["http"] = results
    return after


def atomic_copy(source, target):
    temp = target.with_name("." + target.name + ".dashboard-upgrade")
    if temp.exists():
        raise RuntimeError("Temporary deployment file already exists: " + str(temp))
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    try:
        shutil.copyfile(source, temp)
        temp.chmod(mode)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


def save_record(release, data):
    (release / "record.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def rollback(release, record):
    if record.get("status") not in ("installing", "installed", "deployed", "rollback_failed"):
        raise RuntimeError("This release has no installed changes to roll back")
    expected = record["before"]["files"]
    for name in FILES:
        if digest(TARGET / name) not in (expected[name], record["candidate"][name]):
            raise RuntimeError("Installed file changed after deployment: " + name)
    for name in FILES:
        if expected[name] is not None:
            source = release / "backup" / name
            if digest(source) != expected[name]:
                raise RuntimeError("Backup checksum mismatch: " + name)
            atomic_copy(source, TARGET / name)
        elif (TARGET / name).exists():
            # Only remove a newly installed, still-unmodified file.
            if digest(TARGET / name) != record["candidate"][name]:
                raise RuntimeError("New file changed since deployment: " + name)
            (TARGET / name).unlink()
    if record.get("server_restart", True):
        command("sudo", "-n", "systemctl", "restart", "tetra-dash.service")
    record["status"] = "rolled_back"
    save_record(release, record)
    return record


def main(payload):
    action = payload["action"]
    if action == "inspect":
        return inspect()
    token = payload["release"]
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", token):
        raise RuntimeError("Invalid release ID")
    release = RELEASES / token
    if action == "stage":
        if set(payload["files"]) != set(FILES + TESTS):
            raise RuntimeError("Unexpected candidate file list")
        candidate = release / "candidate"
        candidate.mkdir(parents=True, exist_ok=False)
        expected = {}
        for name, item in payload["files"].items():
            content = base64.b64decode(item["data"], validate=True)
            if hashlib.sha256(content).hexdigest() != item["sha256"]:
                raise RuntimeError("Transfer checksum mismatch: " + name)
            (candidate / name).write_bytes(content)
            expected[name] = item["sha256"]
            if name.endswith(".py"):
                compile(content, name, "exec")
        env = {**os.environ, "TETRA_LAB_CONF": "/dev/null", "PYTHONDONTWRITEBYTECODE": "1"}
        tests = subprocess.run([PYTHON, "-m", "unittest", "test_system_metrics", "test_dashboard"], cwd=candidate,
                               env=env, capture_output=True, text=True, timeout=30)
        if tests.returncode:
            raise RuntimeError("Candidate tests failed:\n" + tests.stdout + tests.stderr)
        record = {"release": token, "status": "staged", "candidate": expected,
                  "before": inspect(), "tests": tests.stdout + tests.stderr}
        save_record(release, record)
        return record
    record = json.loads((release / "record.json").read_text())
    if action == "rollback":
        return rollback(release, record)
    if action == "verify":
        return health(record["before"], record["candidate"])
    if action != "deploy" or record["status"] != "staged":
        raise RuntimeError("Expected a staged release")
    before = inspect()
    assert_station_unchanged(record["before"], before)
    if before["files"] != record["before"]["files"]:
        raise RuntimeError("Installed dashboard changed after staging")
    if before["panel_service"]["ActiveState"] != "active":
        raise RuntimeError("Dashboard isn't active")
    if not TARGET.is_dir() or TARGET.is_symlink():
        raise RuntimeError("Unexpected dashboard directory")
    for name in FILES:
        if digest(release / "candidate" / name) != record["candidate"][name]:
            raise RuntimeError("Candidate checksum mismatch: " + name)
    backup = release / "backup"
    backup.mkdir(exist_ok=False)
    for name in FILES:
        if (TARGET / name).exists():
            shutil.copy2(TARGET / name, backup / name)
    record["before"] = before
    record["server_restart"] = any(before["files"][name] != record["candidate"][name]
                                   for name in ("tetra_dash.py", "system_metrics.py"))
    record["status"] = "installing"
    save_record(release, record)
    try:
        for name in FILES:
            atomic_copy(release / "candidate" / name, TARGET / name)
        record["status"] = "installed"
        save_record(release, record)
        if record["server_restart"]:
            command("sudo", "-n", "systemctl", "restart", "tetra-dash.service")
        deadline = time.monotonic() + 35
        last_error = ""
        while time.monotonic() < deadline:
            try:
                record["after"] = health(before, record["candidate"])
                break
            except Exception as error:
                last_error = str(error)
                time.sleep(1)
        else:
            raise RuntimeError("Readiness check failed: " + last_error)
        record["status"] = "deployed"
        save_record(release, record)
    except Exception as error:
        record["error"] = str(error)
        try:
            rollback(release, record)
        except Exception as restore_error:
            record["status"] = "rollback_failed"
            record["rollback_error"] = str(restore_error)
            save_record(release, record)
        raise RuntimeError(json.dumps(record, ensure_ascii=False)) from error
    return record
