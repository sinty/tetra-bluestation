#!/usr/bin/env python3
"""Stage, deploy, verify or roll back only tetra-dash over the existing SSH alias."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
FILES = ("dash.css", "dash.js", "system_metrics.py", "tetra_dash.py", "dash.html",
         "test_system_metrics.py", "test_dashboard.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "stage", "deploy", "verify", "rollback"), nargs="?", default="inspect")
    parser.add_argument("--host", default="tetrabs-2")
    parser.add_argument("--release")
    args = parser.parse_args()
    if args.action in ("deploy", "verify", "rollback") and not args.release:
        parser.error("--release is required")
    token = args.release or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    payload = {"action": args.action, "release": token}
    if args.action == "stage":
        payload["files"] = {}
        for name in FILES:
            content = (ROOT / name).read_bytes()
            payload["files"][name] = {"data": base64.b64encode(content).decode(), "sha256": hashlib.sha256(content).hexdigest()}
    source = (ROOT / "deploy_dashboard_remote.py").read_text(encoding="utf-8")
    source += "\nprint(json.dumps(main(" + repr(payload) + "), ensure_ascii=False, indent=2))\n"
    result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", args.host,
                             "/home/claude/tetra-dash-venv/bin/python", "-"],
                            input=source.encode(), capture_output=True)
    if result.returncode:
        print(result.stderr.decode("utf-8", "replace"))
        raise SystemExit(result.returncode)
    report = json.loads(result.stdout)
    output = ROOT / "deployment-artifacts"
    output.mkdir(exist_ok=True)
    destination = output / (token + "-" + args.action + ".json")
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {"action": args.action, "release": token, "status": report.get("status", "ok"), "report": str(destination)}
    if "tests" in report:
        summary["tests"] = report["tests"]
    health = report.get("after", report)
    if "dashboard" in health:
        summary["dashboard"] = health["dashboard"]
    print(json.dumps(summary, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
