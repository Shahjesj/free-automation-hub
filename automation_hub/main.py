"""Free Automation Hub — a free, local Zapier-style automation tool.

Build Zaps (trigger + actions), run them on a schedule, via webhook, when a
file appears, or when a row lands in the inbox table. Everything is stored
in a local SQLite database; nothing leaves your computer except the webhook
calls you configure.
"""
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import engine, store

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


class ZapIn(BaseModel):
    name: str = ""
    trigger_type: str = ""
    trigger_config: dict = {}
    actions: list = []
    enabled: bool = True


class InboxIn(BaseModel):
    source: str = ""
    payload: dict = {}


class EventIn(BaseModel):
    event: dict = {}


_stop = threading.Event()
_scheduler_thread = None


def _scheduler_loop():
    while not _stop.wait(2):
        try:
            engine.poll_triggers()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app):
    global _scheduler_thread
    store.init_db()
    _stop.clear()
    _scheduler_thread = threading.Thread(target=_scheduler_loop, daemon=True)
    _scheduler_thread.start()
    yield
    _stop.set()


app = FastAPI(title="Free Automation Hub", version="1.0.0", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"status": "ok", "zaps": len(store.list_zaps())}


@app.get("/api/triggers")
def triggers():
    return {
        "triggers": [
            {"type": "manual", "label": "Manual / test run", "config": {}},
            {"type": "schedule", "label": "Schedule", "config": {"interval_seconds": 60}},
            {"type": "webhook", "label": "Incoming webhook", "config": {}},
            {"type": "file_watch", "label": "New file in folder", "config": {"folder": "data/watch"}},
            {"type": "new_row", "label": "New row in inbox", "config": {}},
        ],
        "actions": [
            {"type": "log", "label": "Write to log"},
            {"type": "notify", "label": "Send notification"},
            {"type": "write_csv", "label": "Append row to CSV"},
            {"type": "webhook", "label": "Call a webhook (HTTP POST)"},
            {"type": "email", "label": "Send email (SMTP or log)"},
            {"type": "python", "label": "Run a Python snippet"},
        ],
    }


@app.get("/api/zaps")
def list_zaps():
    return store.list_zaps()


@app.post("/api/zaps", status_code=201)
def create_zap(payload: ZapIn):
    errors = engine.validate_zap(payload.model_dump())
    if errors:
        raise HTTPException(400, detail=errors)
    return store.create_zap(payload.name, payload.trigger_type,
                            payload.trigger_config, payload.actions, payload.enabled)


@app.get("/api/zaps/{zap_id}")
def get_zap(zap_id: int):
    zap = store.get_zap(zap_id)
    if zap is None:
        raise HTTPException(404, detail="zap not found")
    return zap


@app.put("/api/zaps/{zap_id}")
def update_zap(zap_id: int, payload: ZapIn):
    errors = engine.validate_zap(payload.model_dump())
    if errors:
        raise HTTPException(400, detail=errors)
    zap = store.update_zap(zap_id, payload.name, payload.trigger_type,
                           payload.trigger_config, payload.actions, payload.enabled)
    if zap is None:
        raise HTTPException(404, detail="zap not found")
    return zap


@app.delete("/api/zaps/{zap_id}")
def delete_zap(zap_id: int):
    if store.get_zap(zap_id) is None:
        raise HTTPException(404, detail="zap not found")
    store.delete_zap(zap_id)
    return {"deleted": zap_id}


@app.post("/api/zaps/{zap_id}/toggle")
def toggle_zap(zap_id: int):
    zap = store.get_zap(zap_id)
    if zap is None:
        raise HTTPException(404, detail="zap not found")
    return store.update_zap(zap_id, enabled=not zap["enabled"])


@app.post("/api/zaps/{zap_id}/test")
def test_zap(zap_id: int, payload: EventIn | None = None):
    zap = store.get_zap(zap_id)
    if zap is None:
        raise HTTPException(404, detail="zap not found")
    event = (payload.event if payload else {}) or {"trigger": "manual", "test": True}
    return engine.run_zap(zap, event)


@app.post("/api/zaps/{zap_id}/run")
def run_zap(zap_id: int, payload: EventIn | None = None):
    return test_zap(zap_id, payload)


@app.post("/api/hooks/{zap_id}")
def webhook_hook(zap_id: int, payload: dict):
    zap = store.get_zap(zap_id)
    if zap is None:
        raise HTTPException(404, detail="zap not found")
    if not zap["enabled"]:
        raise HTTPException(409, detail="zap is disabled")
    event = {"trigger": "webhook", **payload}
    return engine.run_zap(zap, event)


@app.post("/api/inbox", status_code=201)
def add_inbox(payload: InboxIn):
    row_id = store.add_inbox_row(payload.source, payload.payload)
    return {"id": row_id, "source": payload.source, "payload": payload.payload}


@app.get("/api/inbox")
def list_inbox():
    return store.list_inbox_rows()


@app.post("/api/triggers/check")
def check_triggers():
    return {"runs": engine.poll_triggers()}


@app.get("/api/runs")
def list_runs(zap_id: int | None = None):
    return store.list_runs(zap_id)


@app.get("/api/notifications")
def list_notifications():
    return store.list_notifications()


@app.post("/api/demo/seed", status_code=201)
def seed_demo():
    """Create the three demo Zaps (idempotent by name)."""
    existing = {z["name"] for z in store.list_zaps()}
    created = []
    demos = [
        ("Demo: hourly ping → webhook + log",
         "schedule", {"interval_seconds": 3600},
         [{"type": "log", "message": "Scheduled ping at {{now}}"},
          {"type": "webhook", "url": "https://httpbin.org/post",
           "body": {"zap": "hourly-ping", "time": "{{now}}"}}]),
        ("Demo: new file → append to CSV",
         "file_watch", {"folder": "data/watch"},
         [{"type": "write_csv", "path": "data/files.csv",
           "fields": {"filename": "{{event.filename}}", "path": "{{event.path}}"}},
          {"type": "notify", "message": "New file spotted: {{event.filename}}"}]),
        ("Demo: new inbox row → email + notify",
         "new_row", {},
         [{"type": "email", "to": "team@example.com",
           "subject": "New {{event.source}} row: {{event.title}}",
           "body": "A new row arrived from {{event.source}}.\n\nDetails: {{event}}"},
          {"type": "notify", "message": "New {{event.source}} row: {{event.title}}"}]),
    ]
    for name, ttype, cfg, actions in demos:
        if name not in existing:
            created.append(store.create_zap(name, ttype, cfg, actions))
    return {"created": len(created), "zaps": created}


app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.get("/")
def index():
    return FileResponse(str(BASE_DIR / "static" / "index.html"))


if __name__ == "__main__":
    import uvicorn

    store.init_db()
    uvicorn.run(app, host="127.0.0.1", port=8000)
