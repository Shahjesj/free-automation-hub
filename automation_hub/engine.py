"""Zap execution engine: triggers, template rendering and actions.

Triggers: manual, schedule (interval), webhook, file_watch (new file in a
folder), new_row (new row in the inbox table).
Actions: log, notify, write_csv, webhook, email, python.

Everything runs locally. The email action writes to a log file unless SMTP
settings are provided in the environment (SMTP_HOST, SMTP_PORT, SMTP_USER,
SMTP_PASS, SMTP_FROM). The python action runs a user snippet in a restricted
namespace with `event` available; it is a local power-user feature, not a
sandbox for untrusted code.
"""
import csv
import io
import json
import os
import re
import smtplib
import sys
import time
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from . import store

TRIGGER_TYPES = {"manual", "schedule", "webhook", "file_watch", "new_row"}
ACTION_TYPES = {"log", "notify", "write_csv", "webhook", "email", "python"}

_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render_template(text, event):
    """Replace {{event.field}} / {{event}} / {{now}} placeholders."""
    if not isinstance(text, str):
        return text

    def repl(match):
        key = match.group(1)
        if key == "event":
            return json.dumps(event)
        if key == "now":
            return datetime.now(timezone.utc).isoformat(timespec="seconds")
        if key.startswith("event."):
            parts = key[6:].split(".")
            value = event
            for part in parts:
                if isinstance(value, dict) and part in value:
                    value = value[part]
                else:
                    return match.group(0)
            return str(value) if not isinstance(value, (dict, list)) else json.dumps(value)
        return match.group(0)

    return _TEMPLATE_RE.sub(repl, text)


def _render_value(value, event):
    if isinstance(value, str):
        return render_template(value, event)
    if isinstance(value, dict):
        return {k: _render_value(v, event) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_value(v, event) for v in value]
    return value


# ---------------------------------------------------------------- actions

def _action_log(action, event, ctx):
    message = render_template(action.get("message", ""), event)
    return {"ok": True, "message": message}


def _action_notify(action, event, ctx):
    message = render_template(action.get("message", ""), event)
    store.add_notification(message)
    return {"ok": True, "message": message}


def _action_write_csv(action, event, ctx):
    path = Path(render_template(action.get("path", "output.csv"), event))
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = action.get("fields") or {}
    row = {col: render_template(tpl, event) for col, tpl in fields.items()}
    exists = path.exists() and path.stat().st_size > 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(row)
    return {"ok": True, "path": str(path), "row": row}


def _action_webhook(action, event, ctx):
    url = render_template(action.get("url", ""), event)
    if not url:
        raise ValueError("webhook action needs a url")
    body = _render_value(action.get("body", event), event)
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method=action.get("method", "POST").upper(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return {"ok": True, "status": resp.status,
                "response": resp.read().decode("utf-8", "replace")[:500]}


def _action_email(action, event, ctx):
    to = render_template(action.get("to", ""), event)
    subject = render_template(action.get("subject", "Automation Hub notification"), event)
    body = render_template(action.get("body", ""), event)
    if not to:
        raise ValueError("email action needs a recipient (to)")
    host = os.environ.get("SMTP_HOST")
    if host:
        msg = EmailMessage()
        msg["From"] = os.environ.get("SMTP_FROM", "automation-hub@localhost")
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        port = int(os.environ.get("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.starttls()
            user = os.environ.get("SMTP_USER")
            if user:
                server.login(user, os.environ.get("SMTP_PASS", ""))
            server.send_message(msg)
        return {"ok": True, "mode": "smtp", "to": to}
    log_path = Path(ctx.get("email_log", "data/emails.log"))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"--- {datetime.now(timezone.utc).isoformat(timespec='seconds')} ---\n"
                f"To: {to}\nSubject: {subject}\n{body}\n\n")
    return {"ok": True, "mode": "logged", "to": to, "log": str(log_path)}


_SAFE_BUILTINS = {
    "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "round": round,
    "str": str, "int": int, "float": float, "bool": bool, "list": list,
    "dict": dict, "sorted": sorted, "range": range, "print": print,
}


def _action_python(action, event, ctx):
    code = action.get("code", "")
    if not code.strip():
        raise ValueError("python action needs code")
    buf = io.StringIO()
    namespace = {"event": event, "__builtins__": _SAFE_BUILTINS}
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        exec(compile(code, "<zap-python>", "exec"), namespace)  # noqa: S102 - local user snippet
    finally:
        sys.stdout = old_stdout
    output = buf.getvalue()
    result = namespace.get("result")
    return {"ok": True, "output": output, "result": result}


_ACTIONS = {
    "log": _action_log,
    "notify": _action_notify,
    "write_csv": _action_write_csv,
    "webhook": _action_webhook,
    "email": _action_email,
    "python": _action_python,
}


def execute_action(action, event, ctx):
    handler = _ACTIONS.get(action.get("type"))
    if handler is None:
        raise ValueError(f"unknown action type: {action.get('type')!r}")
    return handler(action, event, ctx)


# ---------------------------------------------------------------- zap runs

def run_zap(zap, event, ctx=None):
    """Run one zap's actions with `event`, record the run, return the record."""
    ctx = ctx or {}
    lines = []
    status = "success"
    for i, action in enumerate(zap.get("actions") or []):
        try:
            result = execute_action(action, event, ctx)
            lines.append(f"[{i + 1}/{len(zap['actions'])}] {action.get('type')}: ok — {result}")
        except Exception as exc:  # noqa: BLE001 - record and stop
            lines.append(f"[{i + 1}/{len(zap['actions'])}] {action.get('type')}: FAILED — {exc}")
            status = "failed"
            break
    log = "\n".join(lines)
    run_id = store.record_run(zap["id"], status, event, log)
    return {"run_id": run_id, "zap_id": zap["id"], "status": status,
            "event": event, "log": log}


# ---------------------------------------------------------------- triggers

def poll_triggers(ctx=None):
    """Check schedule / file_watch / new_row triggers for enabled zaps.

    Returns a list of run records created. Safe to call repeatedly; state in
    the DB makes each trigger fire only for genuinely new events.
    """
    ctx = ctx or {}
    results = []
    now = time.time()
    for zap in store.list_zaps():
        if not zap["enabled"]:
            continue
        ttype = zap["trigger_type"]
        cfg = zap["trigger_config"]
        try:
            if ttype == "schedule":
                interval = float(cfg.get("interval_seconds", 60))
                key = f"zap:{zap['id']}:last_run"
                last = float(store.get_state(key, "0") or 0)
                if now - last >= interval:
                    store.set_state(key, str(now))
                    results.append(run_zap(zap, {"trigger": "schedule",
                                                 "time": datetime.now(timezone.utc).isoformat()}, ctx))
            elif ttype == "file_watch":
                folder = Path(cfg.get("folder", "data/watch"))
                folder.mkdir(parents=True, exist_ok=True)
                key = f"zap:{zap['id']}:seen_files"
                seen = set(json.loads(store.get_state(key, "[]") or "[]"))
                current = {p.name for p in folder.iterdir() if p.is_file()}
                new = sorted(current - seen)
                if new:
                    store.set_state(key, json.dumps(sorted(current)))
                    for name in new:
                        results.append(run_zap(
                            zap, {"trigger": "file_watch", "filename": name,
                                  "path": str(folder / name)}, ctx))
                else:
                    store.set_state(key, json.dumps(sorted(current)))
            elif ttype == "new_row":
                key = f"zap:{zap['id']}:last_row"
                last_id = int(store.get_state(key, "0") or 0)
                rows = store.list_inbox_rows(after_id=last_id)
                for row in rows:
                    payload = json.loads(row["payload"])
                    results.append(run_zap(
                        zap, {"trigger": "new_row", "source": row["source"],
                              "row_id": row["id"], **payload}, ctx))
                    last_id = row["id"]
                if rows:
                    store.set_state(key, str(last_id))
        except Exception as exc:  # noqa: BLE001 - one bad zap must not stop the rest
            store.record_run(zap["id"], "failed", {"trigger": ttype},
                             f"trigger check failed: {exc}")
    return results


def validate_zap(payload):
    """Return a list of validation error strings (empty = valid)."""
    errors = []
    if not payload.get("name"):
        errors.append("name is required")
    if payload.get("trigger_type") not in TRIGGER_TYPES:
        errors.append(f"trigger_type must be one of {sorted(TRIGGER_TYPES)}")
    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions:
        errors.append("at least one action is required")
    else:
        for i, action in enumerate(actions):
            if action.get("type") not in ACTION_TYPES:
                errors.append(f"actions[{i}].type must be one of {sorted(ACTION_TYPES)}")
    cfg = payload.get("trigger_config") or {}
    if payload.get("trigger_type") == "schedule":
        try:
            if float(cfg.get("interval_seconds", 0)) <= 0:
                errors.append("schedule trigger needs interval_seconds > 0")
        except (TypeError, ValueError):
            errors.append("schedule trigger needs a numeric interval_seconds")
    if payload.get("trigger_type") == "file_watch" and not cfg.get("folder"):
        errors.append("file_watch trigger needs a folder")
    return errors
