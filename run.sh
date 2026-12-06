#!/usr/bin/env bash
# Free Automation Hub — start the web UI at http://127.0.0.1:8000
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
.venv/bin/python -m uvicorn automation_hub.main:app --host 127.0.0.1 --port 8000
