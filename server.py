#!/usr/bin/env python3
"""Provider-neutral editing planner with server-side keys and a daily token ledger."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("COPILOT_USAGE_DB", ROOT / "usage.sqlite3"))
BASE_URL = os.environ.get("AI_BASE_URL", "").rstrip("/")
API_KEY = os.environ.get("AI_API_KEY", "")
MODEL = os.environ.get("AI_MODEL", "")
MAX_OUTPUT = min(max(int(os.environ.get("AI_MAX_OUTPUT_TOKENS", "2048")), 64), 16384)
DAILY_BUDGET = max(int(os.environ.get("AI_DAILY_TOKEN_BUDGET", "20000")), 0)
LOCK = threading.Lock()
SYSTEM = """You are a video editing planner. Return only JSON with this shape:
{"title": string, "summary": string, "segments": [{"start": number, "end": number, "action": string, "reason": string}], "captions": [{"start": number, "end": number, "text": string}]}
Use seconds, keep times within the supplied duration, and never claim that edits have been rendered."""

def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, day TEXT NOT NULL, model TEXT NOT NULL, prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL, created_at INTEGER NOT NULL)")
    return db

def total_for_today(db):
    row = db.execute("SELECT COALESCE(SUM(prompt_tokens + completion_tokens),0) FROM usage WHERE day=?", (date.today().isoformat(),)).fetchone()
    return int(row[0])

class Handler(BaseHTTPRequestHandler):
    server_version = "FrameforgeCopilot/1.0"
    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def reply(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def body(self, limit=24000):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > limit:
            raise ValueError("Request body is empty or too large.")
        value = json.loads(self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object.")
        return value

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"ok": True, "configured": bool(BASE_URL and API_KEY and MODEL), "model": MODEL or None, "maxOutputTokens": MAX_OUTPUT, "dailyTokenBudget": DAILY_BUDGET})
        if self.path == "/usage":
            db = connect()
            try:
                used = total_for_today(db)
                return self.reply(200, {"date": date.today().isoformat(), "usedTokens": used, "dailyTokenBudget": DAILY_BUDGET, "remainingTokens": max(0, DAILY_BUDGET-used)})
            finally:
                db.close()
        return self.reply(404, {"error": "Not found."})

    def do_POST(self):
        if self.path != "/v1/plan":
            return self.reply(404, {"error": "Not found."})
        if not (BASE_URL and API_KEY and MODEL):
            return self.reply(503, {"error": "Set AI_BASE_URL, AI_API_KEY, and AI_MODEL on the server."})
        try:
            payload = self.body()
            goal = str(payload.get("goal", "")).strip()
            duration = float(payload.get("durationSeconds", 0))
            style = str(payload.get("style", "clean and engaging")).strip()[:120]
            if not goal or len(goal) > 12000 or not 0 < duration <= 28800:
                return self.reply(400, {"error": "Provide a goal up to 12,000 characters and a duration from 0 to 28,800 seconds."})
            requested = int(payload.get("maxTokens", MAX_OUTPUT))
            limit = min(max(requested, 64), MAX_OUTPUT)
            user_prompt = json.dumps({"goal": goal, "duration_seconds": duration, "style": style})
            with LOCK:
                db = connect()
                try:
                    used = total_for_today(db)
                    if used + limit > DAILY_BUDGET:
                        return self.reply(429, {"error": "Daily token budget would be exceeded.", "usedTokens": used, "remainingTokens": max(0, DAILY_BUDGET-used)})
                    db.close()
                    request_body = json.dumps({
                        "model": MODEL, "temperature": 0.25, "max_tokens": limit,
                        "response_format": {"type": "json_object"},
                        "messages": [{"role":"system","content":SYSTEM},{"role":"user","content":user_prompt}]
                    }).encode()
                    endpoint = BASE_URL if BASE_URL.endswith("/chat/completions") else BASE_URL + "/chat/completions"
                    req = Request(endpoint, data=request_body, headers={"Authorization":"Bearer "+API_KEY,"Content-Type":"application/json"}, method="POST")
                    with urlopen(req, timeout=90) as response:
                        result = json.loads(response.read(2_000_000))
                    message = result["choices"][0]["message"]["content"]
                    plan = json.loads(message)
                    if not isinstance(plan, dict) or not isinstance(plan.get("segments"), list):
                        raise ValueError("Provider response does not match the edit-plan schema.")
                    for segment in plan["segments"]:
                        start, end = float(segment["start"]), float(segment["end"])
                        if start < 0 or end <= start or end > duration:
                            raise ValueError("Provider returned a segment outside the video duration.")
                    usage = result.get("usage", {})
                    prompt_tokens = max(0, int(usage.get("prompt_tokens", 0)))
                    completion_tokens = max(0, int(usage.get("completion_tokens", 0)))
                    db = connect()
                    db.execute("INSERT INTO usage(day,model,prompt_tokens,completion_tokens,created_at) VALUES(?,?,?,?,?)", (date.today().isoformat(), MODEL, prompt_tokens, completion_tokens, int(time.time())))
                    db.commit()
                    used = total_for_today(db)
                    db.close()
                    return self.reply(200, {"plan": plan, "model": result.get("model", MODEL), "usage": {"promptTokens":prompt_tokens,"completionTokens":completion_tokens,"dailyUsedTokens":used,"dailyBudget":DAILY_BUDGET}})
                finally:
                    try: db.close()
                    except Exception: pass
        except HTTPError as exc:
            detail = exc.read(1500).decode("utf-8", "replace")
            return self.reply(502, {"error": "Provider returned HTTP " + str(exc.code), "detail": detail})
        except (URLError, TimeoutError) as exc:
            return self.reply(502, {"error": "Provider request failed: " + str(exc)})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return self.reply(400, {"error": str(exc) or "Invalid request or provider response."})

def main():
    host = os.environ.get("COPILOT_HOST", "127.0.0.1")
    port = int(os.environ.get("COPILOT_PORT", "4180"))
    print(f"Frameforge Copilot listening at http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()

if __name__ == "__main__":
    main()
