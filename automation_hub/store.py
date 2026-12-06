"""SQLite storage for Free Automation Hub.

Tables:
- zaps: automation definitions (trigger + actions)
- runs: execution history for every zap run
- inbox: rows that "new row" triggers watch
- notifications: messages written by the notify action
- state: per-zap trigger bookkeeping (last run time, seen files, last row id)
"""
import json
import os
import sqlite3
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "automation.db"


def db_path():
    return Path(os.environ.get("AUTOMATION_HUB_DB", DEFAULT_DB))


def connect(path=None):
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS zaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    trigger_type TEXT NOT NULL,
    trigger_config TEXT NOT NULL DEFAULT '{}',
    actions TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zap_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    event TEXT NOT NULL DEFAULT '{}',
    log TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def init_db(path=None):
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def row_to_dict(row):
    return dict(row) if row is not None else None


def zap_to_dict(row):
    d = row_to_dict(row)
    if d is None:
        return None
    d["trigger_config"] = json.loads(d["trigger_config"])
    d["actions"] = json.loads(d["actions"])
    d["enabled"] = bool(d["enabled"])
    return d


def create_zap(name, trigger_type, trigger_config, actions, enabled=True):
    conn = connect()
    cur = conn.execute(
        "INSERT INTO zaps (name, trigger_type, trigger_config, actions, enabled)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, trigger_type, json.dumps(trigger_config), json.dumps(actions), 1 if enabled else 0),
    )
    conn.commit()
    zap_id = cur.lastrowid
    conn.close()
    # A schedule zap first fires after its interval elapses, not at creation.
    if trigger_type == "schedule":
        import time
        set_state(f"zap:{zap_id}:last_run", str(time.time()))
    return get_zap(zap_id)


def get_zap(zap_id):
    conn = connect()
    row = conn.execute("SELECT * FROM zaps WHERE id = ?", (zap_id,)).fetchone()
    conn.close()
    return zap_to_dict(row)


def list_zaps():
    conn = connect()
    rows = conn.execute("SELECT * FROM zaps ORDER BY id").fetchall()
    conn.close()
    return [zap_to_dict(r) for r in rows]


def update_zap(zap_id, name=None, trigger_type=None, trigger_config=None, actions=None, enabled=None):
    zap = get_zap(zap_id)
    if zap is None:
        return None
    if name is not None:
        zap["name"] = name
    if trigger_type is not None:
        zap["trigger_type"] = trigger_type
    if trigger_config is not None:
        zap["trigger_config"] = trigger_config
    if actions is not None:
        zap["actions"] = actions
    if enabled is not None:
        zap["enabled"] = enabled
    conn = connect()
    conn.execute(
        "UPDATE zaps SET name=?, trigger_type=?, trigger_config=?, actions=?, enabled=? WHERE id=?",
        (zap["name"], zap["trigger_type"], json.dumps(zap["trigger_config"]),
         json.dumps(zap["actions"]), 1 if zap["enabled"] else 0, zap_id),
    )
    conn.commit()
    conn.close()
    return get_zap(zap_id)


def delete_zap(zap_id):
    conn = connect()
    conn.execute("DELETE FROM zaps WHERE id = ?", (zap_id,))
    conn.execute("DELETE FROM runs WHERE zap_id = ?", (zap_id,))
    conn.commit()
    conn.close()


def record_run(zap_id, status, event, log):
    conn = connect()
    cur = conn.execute(
        "INSERT INTO runs (zap_id, status, event, log) VALUES (?, ?, ?, ?)",
        (zap_id, status, json.dumps(event), log),
    )
    conn.commit()
    run_id = cur.lastrowid
    conn.close()
    return run_id


def list_runs(zap_id=None, limit=100):
    conn = connect()
    if zap_id is not None:
        rows = conn.execute(
            "SELECT * FROM runs WHERE zap_id = ? ORDER BY id DESC LIMIT ?",
            (zap_id, limit)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]


def add_inbox_row(source, payload):
    conn = connect()
    cur = conn.execute(
        "INSERT INTO inbox (source, payload) VALUES (?, ?)",
        (source, json.dumps(payload)),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def list_inbox_rows(after_id=0, limit=100):
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM inbox WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit)).fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]


def add_notification(message):
    conn = connect()
    conn.execute("INSERT INTO notifications (message) VALUES (?)", (message,))
    conn.commit()
    conn.close()


def list_notifications(limit=100):
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]


def get_state(key, default=None):
    conn = connect()
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_state(key, value):
    conn = connect()
    conn.execute(
        "INSERT INTO state (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()
