"""End-to-end demo: run 3 real Zaps and record their outputs.

1. Scheduled webhook call — a schedule Zap (every 3 s) POSTs to a local
   echo server and writes a log line.
2. File watcher -> CSV — a file_watch Zap appends new filenames to a CSV.
3. Form -> email log — a new_row Zap sends an email (logged, no SMTP) and
   a notification when a row lands in the inbox.

Writes samples/demo_results.json plus copies of the generated CSV and
email log into samples/. Run: .venv/bin/python demo.py
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:8000"


def api(method, path, payload=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


class Echo(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        Echo.received.append(json.loads(self.rfile.read(length) or b"{}"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args):
        pass


def wait_up(timeout=20):
    for _ in range(timeout * 5):
        try:
            api("GET", "/api/health")
            return True
        except Exception:
            time.sleep(0.2)
    return False


def main():
    # Fresh database for a reproducible demo.
    db = ROOT / "data" / "automation.db"
    if db.exists():
        db.unlink()
    for name in ("files.csv", "emails.log"):
        p = ROOT / "data" / name
        if p.exists():
            p.unlink()

    echo = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    echo_url = f"http://127.0.0.1:{echo.server_address[1]}/hook"

    env = dict(os.environ, AUTOMATION_HUB_DB=str(db))
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "automation_hub.main:app",
         "--host", "127.0.0.1", "--port", "8000"],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results = {}
    try:
        assert wait_up(), "server did not start"

        # --- Demo 1: scheduled webhook call -------------------------------
        zap1 = api("POST", "/api/zaps", {
            "name": "Demo 1: every 3s ping the webhook",
            "trigger_type": "schedule", "trigger_config": {"interval_seconds": 3},
            "actions": [
                {"type": "log", "message": "Scheduled ping at {{now}}"},
                {"type": "webhook", "url": echo_url,
                 "body": {"zap": "scheduled-ping", "time": "{{now}}"}},
            ]})
        time.sleep(8)  # background scheduler fires ~2-3 times
        api("POST", "/api/triggers/check")
        runs1 = [r for r in api("GET", "/api/runs") if r["zap_id"] == zap1["id"]]
        results["demo1_schedule_webhook"] = {
            "zap": zap1["name"], "runs": len(runs1),
            "echo_server_hits": len(Echo.received),
            "echo_payloads": Echo.received[:2],
            "last_run_status": runs1[0]["status"] if runs1 else None,
        }
        assert len(runs1) >= 2, "schedule zap should have run at least twice"
        assert len(Echo.received) >= 2, "echo server should have been hit"

        # --- Demo 2: file watcher -> CSV ----------------------------------
        watch = ROOT / "data" / "watch"
        watch.mkdir(parents=True, exist_ok=True)
        zap2 = api("POST", "/api/zaps", {
            "name": "Demo 2: new file -> CSV row",
            "trigger_type": "file_watch", "trigger_config": {"folder": "data/watch"},
            "actions": [
                {"type": "write_csv", "path": "data/files.csv",
                 "fields": {"filename": "{{event.filename}}",
                            "path": "{{event.path}}"}},
                {"type": "notify", "message": "New file spotted: {{event.filename}}"},
            ]})
        (watch / "invoice-1042.pdf").write_text("fake pdf")
        (watch / "photo.png").write_text("fake png")
        api("POST", "/api/triggers/check")
        csv_text = (ROOT / "data" / "files.csv").read_text()
        runs2 = [r for r in api("GET", "/api/runs") if r["zap_id"] == zap2["id"]]
        results["demo2_file_watch_csv"] = {
            "zap": zap2["name"], "runs": len(runs2), "csv": csv_text.strip(),
            "notifications": [n["message"] for n in api("GET", "/api/notifications")],
        }
        assert "invoice-1042.pdf" in csv_text and "photo.png" in csv_text
        assert len(runs2) == 2

        # --- Demo 3: inbox row -> email log + notify -----------------------
        zap3 = api("POST", "/api/zaps", {
            "name": "Demo 3: new form row -> email + notify",
            "trigger_type": "new_row", "trigger_config": {},
            "actions": [
                {"type": "email", "to": "team@example.com",
                 "subject": "New {{event.source}} row: {{event.title}}",
                 "body": "A new row arrived from {{event.source}}.\n\nDetails: {{event}}"},
                {"type": "notify", "message": "New {{event.source}} row: {{event.title}}"},
            ]})
        row = api("POST", "/api/inbox", {
            "source": "contact-form",
            "payload": {"title": "Pricing question", "name": "Asha Verma",
                        "email": "asha@example.com"}})
        api("POST", "/api/triggers/check")
        runs3 = [r for r in api("GET", "/api/runs") if r["zap_id"] == zap3["id"]]
        email_log = (ROOT / "data" / "emails.log").read_text()
        results["demo3_inbox_email"] = {
            "zap": zap3["name"], "inbox_row_id": row["id"], "runs": len(runs3),
            "run_status": runs3[0]["status"] if runs3 else None,
            "email_logged": "team@example.com" in email_log
                            and "Pricing question" in email_log,
            "email_excerpt": email_log.strip().splitlines()[:5],
        }
        assert runs3 and runs3[0]["status"] == "success"
        assert results["demo3_inbox_email"]["email_logged"]

        results["summary"] = {
            "total_zaps": len(api("GET", "/api/zaps")),
            "total_runs": len(api("GET", "/api/runs")),
            "all_demo_zaps_passed": True,
        }
        print(json.dumps(results, indent=2))
    finally:
        server.terminate()
        server.wait(timeout=10)
        echo.shutdown()

    out = ROOT / "samples" / "demo_results.json"
    out.write_text(json.dumps(results, indent=2))
    shutil.copy(ROOT / "data" / "files.csv", ROOT / "samples" / "files.csv")
    shutil.copy(ROOT / "data" / "emails.log", ROOT / "samples" / "emails.log")
    print(f"\nDemo results written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
