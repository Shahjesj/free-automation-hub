@echo off
REM Free Automation Hub — start the web UI at http://127.0.0.1:8000
cd /d %~dp0
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\pip install -r requirements.txt
)
.venv\Scripts\python -m uvicorn automation_hub.main:app --host 127.0.0.1 --port 8000
