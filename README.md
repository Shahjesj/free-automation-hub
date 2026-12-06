# Free Automation Hub — a free, local Zapier alternative

Build automations ("Zaps") with a trigger + one or more actions. No account,
no subscription, no cloud — everything runs on your own computer and lives in
a local SQLite database.

> **Not affiliated with Zapier.** Original code, original UI, inspired by the
> *idea* of trigger → action automation. Zapier is a trademark of Zapier, Inc.

![Free Automation Hub](docs/screenshot.png)

## Features

**Triggers** — what starts a Zap:

| Trigger | How it works |
|---|---|
| Manual / test run | Run it by hand from the Test button |
| Schedule | Runs every N seconds (background scheduler, checked every 2 s) |
| Webhook | Anything POSTs JSON to `/api/hooks/<zap id>` |
| New file in folder | Watches a folder; fires once per new file |
| New row in inbox | Fires when a row is added via `POST /api/inbox` |

**Actions** — what a Zap does (chain as many as you like):

| Action | What it does |
|---|---|
| Write to log | Records a message (supports `{{event.field}}` templates) |
| Send notification | Writes to the in-app notifications feed |
| Append row to CSV | Adds a row to a CSV file (creates it + header if needed) |
| Call a webhook | HTTP POST with a JSON body to any URL |
| Send email | Real SMTP if `SMTP_HOST` is set, otherwise writes to `data/emails.log` |
| Run a Python snippet | Runs your code with `event` available; set `result` to return a value |

**Plus:** enable/disable Zaps, test-run any Zap, full run history with
success/failure + per-step logs, `{{event.field}}` / `{{event}}` / `{{now}}`
templates in every text field, and a one-click demo seeder.

## Quick start

```bash
./run.sh            # macOS/Linux — opens http://127.0.0.1:8000
run.bat             # Windows
# or: python -m uvicorn automation_hub.main:app --host 127.0.0.1 --port 8000
```

Click **Load demo Zaps** to get three working examples, then **Check triggers
now** to fire the file/inbox ones, or use the Test button on any Zap.

## Demo Zaps (verified end-to-end — see `samples/demo_results.json`)

1. **Scheduled webhook call** — every 3 s a Zap POSTs to a local echo server
   and logs the ping. Result: 2 runs, 2 webhook hits, both `success`.
2. **File watcher → CSV** — two new files (`invoice-1042.pdf`, `photo.png`)
   appeared in `data/watch`; each appended a row to `data/files.csv` and
   raised a notification. Result: 2 runs, both `success`.
3. **Form row → email + notify** — a contact-form row landed in the inbox;
   an email was logged to `data/emails.log` and a notification raised.
   Result: 1 run, `success`.

Run the demo yourself:

```bash
.venv/bin/python demo.py
```

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Health + Zap count |
| `GET/POST /api/zaps` | List / create Zaps |
| `GET/PUT/DELETE /api/zaps/{id}` | Read / update / delete one Zap |
| `POST /api/zaps/{id}/toggle` | Enable / disable |
| `POST /api/zaps/{id}/test` | Test-run with an optional event |
| `POST /api/hooks/{zap_id}` | Webhook trigger (JSON body = event) |
| `POST /api/inbox` | Add an inbox row (fires new_row Zaps) |
| `POST /api/triggers/check` | Poll schedule / file / inbox triggers now |
| `GET /api/runs` | Run history (`?zap_id=` to filter) |
| `GET /api/notifications` | Notification feed |
| `POST /api/demo/seed` | Create the three demo Zaps |

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
# 16 passed — every trigger and action, including a real local webhook
# endpoint, CSV appends, Python snippets, email logging, and the
# once-per-interval schedule guarantee.
```

## Honest limitations

- **Single user, local only** — no accounts, no multi-user workspaces, no
  cloud sync. Your Zaps live in `data/automation.db`.
- **No built-in app integrations** — unlike Zapier there are no 8,000+
  third-party apps; you connect things with webhooks, files, and CSVs.
- **Schedule granularity is seconds** (minimum 5 s in the UI) with a 2 s
  poll loop — not a cron replacement for sub-second timing.
- **Email needs SMTP config** (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
  `SMTP_PASS`, `SMTP_FROM`) to actually send; without it, emails are only
  logged to `data/emails.log`.
- **The Python action runs your own snippets** in a restricted namespace —
  it is a local power-user feature, not a sandbox for untrusted code.
- **No timezones or calendars** — schedule intervals are plain seconds.
