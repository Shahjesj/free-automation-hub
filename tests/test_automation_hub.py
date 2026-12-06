"""Tests for Free Automation Hub — every trigger and action, end to end."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# Isolated temp DB, set before the app is imported.
TMP = Path(__file__).resolve().parent.parent / ".test-tmp"
TMP.mkdir(exist_ok=True)
os.environ["AUTOMATION_HUB_DB"] = str(TMP / "test.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from automation_hub import store  # noqa: E402
from automation_hub.main import app  # noqa: E402


@pytest.fixture()
def client():
    store.init_db()
    conn = store.connect()
    for table in ("runs", "zaps", "inbox", "notifications", "state"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()
    with TestClient(app) as c:
        yield c


def make_zap(client, name="Test zap", trigger="manual", cfg=None, actions=None):
    payload = {
        "name": name,
        "trigger_type": trigger,
        "trigger_config": cfg or {},
        "actions": actions or [{"type": "log", "message": "hello {{event.name}}"}],
    }
    r = client.post("/api/zaps", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------ basics

def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_trigger_and_action_metadata(client):
    r = client.get("/api/triggers")
    types = {t["type"] for t in r.json()["triggers"]}
    assert types == {"manual", "schedule", "webhook", "file_watch", "new_row"}
    actions = {a["type"] for a in r.json()["actions"]}
    assert actions == {"log", "notify", "write_csv", "webhook", "email", "python"}


def test_create_zap_validation(client):
    bad = {"name": "x", "trigger_type": "teleport", "trigger_config": {},
           "actions": [{"type": "log", "message": "hi"}]}
    assert client.post("/api/zaps", json=bad).status_code == 400
    no_actions = {"name": "x", "trigger_type": "manual", "trigger_config": {}, "actions": []}
    assert client.post("/api/zaps", json=no_actions).status_code == 400
    no_name = {"name": "", "trigger_type": "manual", "trigger_config": {},
               "actions": [{"type": "log", "message": "hi"}]}
    assert client.post("/api/zaps", json=no_name).status_code == 400
    bad_schedule = {"name": "x", "trigger_type": "schedule",
                    "trigger_config": {"interval_seconds": 0},
                    "actions": [{"type": "log", "message": "hi"}]}
    assert client.post("/api/zaps", json=bad_schedule).status_code == 400


def test_crud_and_toggle(client):
    zap = make_zap(client)
    assert client.get(f"/api/zaps/{zap['id']}").json()["name"] == "Test zap"
    assert len(client.get("/api/zaps").json()) == 1
    r = client.put(f"/api/zaps/{zap['id']}", json={
        "name": "Renamed", "trigger_type": "manual", "trigger_config": {},
        "actions": [{"type": "log", "message": "hi"}], "enabled": True})
    assert r.status_code == 200 and r.json()["name"] == "Renamed"
    r = client.post(f"/api/zaps/{zap['id']}/toggle")
    assert r.json()["enabled"] is False
    r = client.post(f"/api/zaps/{zap['id']}/toggle")
    assert r.json()["enabled"] is True
    assert client.delete(f"/api/zaps/{zap['id']}").status_code == 200
    assert client.get(f"/api/zaps/{zap['id']}").status_code == 404


# ------------------------------------------------------------ runs

def test_manual_test_run_and_history(client):
    zap = make_zap(client)
    r = client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"name": "Shakhar"}})
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    assert "hello Shakhar" in r.json()["log"]
    runs = client.get(f"/api/runs?zap_id={zap['id']}").json()
    assert len(runs) == 1
    assert runs[0]["status"] == "success"


def test_webhook_trigger(client):
    zap = make_zap(client, trigger="webhook")
    r = client.post(f"/api/hooks/{zap['id']}", json={"name": "Webhook Fan"})
    assert r.status_code == 200
    assert "hello Webhook Fan" in r.json()["log"]
    assert len(client.get("/api/runs").json()) == 1


def test_disabled_zap_webhook_rejected(client):
    zap = make_zap(client, trigger="webhook")
    client.post(f"/api/zaps/{zap['id']}/toggle")
    assert client.post(f"/api/hooks/{zap['id']}", json={}).status_code == 409
    assert client.get("/api/runs").json() == []


def test_failing_action_records_failed_run(client):
    zap = make_zap(client, actions=[{"type": "webhook", "url": ""}])
    r = client.post(f"/api/zaps/{zap['id']}/test", json={"event": {}})
    assert r.json()["status"] == "failed"
    assert "FAILED" in r.json()["log"]


# ------------------------------------------------------------ actions

class _Echo(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        _Echo.received.append(json.loads(self.rfile.read(length) or b"{}"))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args):
        pass


@pytest.fixture()
def echo_server():
    _Echo.received.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/hook"
    server.shutdown()


def test_webhook_action_calls_endpoint(client, echo_server):
    zap = make_zap(client, actions=[
        {"type": "webhook", "url": echo_server, "body": {"hello": "{{event.name}}"}}])
    r = client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"name": "World"}})
    assert r.json()["status"] == "success"
    assert _Echo.received == [{"hello": "World"}]


def test_write_csv_action(client, tmp_path):
    csv_path = tmp_path / "out.csv"
    zap = make_zap(client, actions=[
        {"type": "write_csv", "path": str(csv_path),
         "fields": {"name": "{{event.name}}", "score": "{{event.score}}"}}])
    client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"name": "Asha", "score": 42}})
    client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"name": "Ravi", "score": 7}})
    rows = csv_path.read_text().strip().splitlines()
    assert rows[0] == "name,score"
    assert rows[1] == "Asha,42"
    assert rows[2] == "Ravi,7"


def test_python_action(client):
    zap = make_zap(client, actions=[
        {"type": "python", "code": "print('double is', event['n'] * 2)\nresult = event['n'] * 2"}])
    r = client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"n": 21}})
    assert r.json()["status"] == "success"
    assert "double is 42" in r.json()["log"]


def test_email_action_logged_without_smtp(client):
    log_path = Path("data/emails.log")
    if log_path.exists():
        log_path.unlink()
    zap = make_zap(client, actions=[
        {"type": "email", "to": "team@example.com", "subject": "Hi {{event.name}}",
         "body": "Body for {{event.name}}"}])
    r = client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"name": "Mina"}})
    assert r.json()["status"] == "success"
    assert "logged" in r.json()["log"]
    text = log_path.read_text()
    assert "team@example.com" in text and "Hi Mina" in text


def test_notify_action(client):
    zap = make_zap(client, actions=[{"type": "notify", "message": "Ping {{event.who}}"}])
    client.post(f"/api/zaps/{zap['id']}/test", json={"event": {"who": "Boss"}})
    notifs = client.get("/api/notifications").json()
    assert len(notifs) == 1
    assert notifs[0]["message"] == "Ping Boss"


# ------------------------------------------------------------ triggers

def test_new_row_trigger(client):
    zap = make_zap(client, trigger="new_row",
                   actions=[{"type": "notify", "message": "Row: {{event.title}}"}])
    client.post("/api/inbox", json={"source": "form", "payload": {"title": "First lead"}})
    r = client.post("/api/triggers/check")
    assert r.status_code == 200
    notifs = client.get("/api/notifications").json()
    assert any(n["message"] == "Row: First lead" for n in notifs)
    # Second check must not re-fire for the same row.
    before = len(client.get("/api/runs").json())
    client.post("/api/triggers/check")
    assert len(client.get("/api/runs").json()) == before


def test_file_watch_trigger(client, tmp_path):
    watch = tmp_path / "watch"
    watch.mkdir()
    out_csv = tmp_path / "files.csv"
    zap = make_zap(client, trigger="file_watch", cfg={"folder": str(watch)},
                   actions=[{"type": "write_csv", "path": str(out_csv),
                             "fields": {"filename": "{{event.filename}}"}}])
    (watch / "invoice.pdf").write_text("fake pdf")
    client.post("/api/triggers/check")
    assert "invoice.pdf" in out_csv.read_text()
    assert len(client.get("/api/runs").json()) == 1


def test_schedule_trigger_fires_once_per_interval(client):
    zap = make_zap(client, trigger="schedule", cfg={"interval_seconds": 3600},
                   actions=[{"type": "log", "message": "tick"}])
    # A fresh schedule zap must not fire immediately — backdate its last run.
    store.set_state(f"zap:{zap['id']}:last_run", "0")
    time.sleep(0.2)
    client.post("/api/triggers/check")
    runs = [r for r in client.get("/api/runs").json() if r["zap_id"] == zap["id"]]
    assert len(runs) == 1
    client.post("/api/triggers/check")
    runs = [r for r in client.get("/api/runs").json() if r["zap_id"] == zap["id"]]
    assert len(runs) == 1  # interval not elapsed — must not re-fire
