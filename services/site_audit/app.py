"""Site Audit dashboard: one URL -> six engines, results side by side.

All selected engines run at once, each in its own worker thread driving its tool, so a
full audit finishes in about 2 minutes at the default limits (100 pages). The site gets
several crawlers at the same time. Each engine's results are shown as the tool reported
them, and the job carries one overall percent (0-100) for the progress bar.

Runs as an internal service for the signalor.ai backend (Docker, see Dockerfile) and as a
local dashboard (python app.py, page at /). Settings come from the environment:
  SITE_AUDIT_HOST / SITE_AUDIT_PORT   where to listen (default 127.0.0.1:8040)
  SITE_AUDIT_RUNS_DIR                 where run files go (default ./runs)
  SITE_AUDIT_TOKEN                    when set, /api and /runs require "Authorization: Bearer <token>"
  SITE_AUDIT_MAX_RUNNING              audits at once; more get 429 (default 1, 0 = no limit)
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import shutil
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import engines
import overview

HOST = os.getenv("SITE_AUDIT_HOST", "127.0.0.1")
PORT = int(os.getenv("SITE_AUDIT_PORT", "8040"))
HERE = Path(__file__).resolve().parent
RUNS = Path(os.getenv("SITE_AUDIT_RUNS_DIR", str(HERE / "runs")))
TOKEN = os.getenv("SITE_AUDIT_TOKEN", "")
MAX_RUNNING = int(os.getenv("SITE_AUDIT_MAX_RUNNING", "1"))
RETRY_AFTER_SEC = 30
KEEP_JOBS = 50  # finished jobs kept in memory; older ones are dropped (their files stay)
DEFAULT_MAX_PAGES = 100
MAX_PAGES_LIMIT = 500
DEFAULT_PROMPTS = 4
JOBS: dict[str, dict] = {}
PREVIOUS: dict[str, dict | None] = {}  # job id -> previous run's Prompt Rank results


def start(url: str, selected: list[str], opts: dict) -> str:
    prune_jobs()
    job_id = uuid.uuid4().hex[:10]
    folder = RUNS / job_id
    folder.mkdir(parents=True, exist_ok=True)
    job = {"id": job_id, "url": url, "options": opts, "engines": selected, "started_at": time.time()}
    for name in engines.RUNNERS:
        job[name] = {"status": "running" if name in selected else "skipped"}
    JOBS[job_id] = job
    for name in selected:
        threading.Thread(
            target=engines.RUNNERS[name], args=(job[name], url, folder, opts), daemon=True
        ).start()
    return job_id


def snapshot(job: dict) -> dict:
    """The job plus its live overall percent and elapsed seconds."""
    finished = all(job[n]["status"] in ("done", "error") for n in job["engines"])
    if finished and "seconds" not in job:
        job["seconds"] = round(
            max(job[n].get("started_at", 0) + job[n].get("seconds", 0) for n in job["engines"])
            - job["started_at"],
            1,
        )
    prompts = (job.get("prompts") or {}).get("result")
    return {
        **job,
        "percent": engines.overall_percent(job, RUNS / job["id"]),
        "finished": finished,
        "elapsed": job.get("seconds", round(time.time() - job["started_at"], 1)),
        "overview": overview.build(job, prompts, previous_prompts(job) if prompts else None),
    }


def previous_prompts(job: dict) -> dict | None:
    """Prompt Rank's results from the latest earlier run on the same site (for the changes columns)."""
    if job["id"] in PREVIOUS:
        return PREVIOUS[job["id"]]
    domain = job["prompts"]["result"].get("domain")
    mine = RUNS / job["id"] / "prompts.json"
    earlier = sorted(
        (
            f
            for f in RUNS.glob("*/prompts.json")
            if f != mine and mine.exists() and f.stat().st_mtime < mine.stat().st_mtime
        ),
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    found = None
    for f in earlier:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("domain") == domain and data.get("status") == "done":
            found = data
            break
    PREVIOUS[job["id"]] = found  # kept outside the job so it is not sent to the page
    return found


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        """With SITE_AUDIT_TOKEN set, the API and run files need the bearer token."""
        if not TOKEN:
            return True
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(given, TOKEN)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path.startswith(("/api/", "/runs/")) and not self._authorized():
            return self._send(401, b'{"error":"unauthorized"}')
        if path == "/health":
            return self._send(200, b'{"ok":true}')
        if path in ("/", "/index.html"):
            # The dashboard page is for local use; behind a public domain (token set) it is off.
            if TOKEN:
                return self._send(404, b'{"error":"not found"}')
            return self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path.startswith("/api/job/"):
            job = JOBS.get(path.rsplit("/", 1)[-1])
            if not job:
                return self._send(404, b'{"error":"not found"}')
            return self._send(200, json.dumps(snapshot(job)).encode())
        if path.startswith("/runs/"):
            return self._serve_run_file(unquote(path[len("/runs/") :]))
        self._send(404, b'{"error":"not found"}')

    def _serve_run_file(self, rel: str) -> None:
        """A tool's own report files (HTML reports, Lighthouse pages), only from inside runs/<job>/."""
        job_id = rel.split("/", 1)[0]
        target = (RUNS / rel).resolve()
        if job_id not in JOBS or not target.is_file() or not target.is_relative_to((RUNS / job_id).resolve()):
            return self._send(404, b'{"error":"not found"}')
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

    def do_POST(self) -> None:
        if self.path != "/api/start":
            return self._send(404, b'{"error":"not found"}')
        if not self._authorized():
            return self._send(401, b'{"error":"unauthorized"}')
        if MAX_RUNNING and running_count() >= MAX_RUNNING:
            self.send_response(429)
            self.send_header("Retry-After", str(RETRY_AFTER_SEC))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"an audit is already running, try again shortly"}')
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._send(400, b'{"error":"invalid JSON"}')
        url = (body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if "." not in (urlparse(url).hostname or ""):
            return self._send(400, b'{"error":"enter a website, e.g. example.com"}')
        selected = [e for e in body.get("engines") or [] if e in engines.RUNNERS] or list(engines.RUNNERS)
        opts = {
            "max_pages": max(10, min(int(body.get("max_pages") or DEFAULT_MAX_PAGES), MAX_PAGES_LIMIT)),
            "prompts": max(1, min(int(body.get("prompts") or DEFAULT_PROMPTS), 12)),
        }
        self._send(200, json.dumps({"id": start(url, selected, opts)}).encode())

    def log_message(self, *args) -> None:
        pass


def running_count() -> int:
    return sum(1 for j in JOBS.values() if any(j[n]["status"] == "running" for n in j["engines"]))


def prune_jobs() -> None:
    """Keep memory bounded: drop the oldest finished jobs past KEEP_JOBS."""
    finished = [k for k, j in JOBS.items() if not any(j[n]["status"] == "running" for n in j["engines"])]
    for k in finished[:-KEEP_JOBS]:
        JOBS.pop(k, None)
        PREVIOUS.pop(k, None)


if __name__ == "__main__":
    for tool in (engines.CODOSEO, engines.GEO, engines.SITEONE, engines.UNLIGHTHOUSE):
        if not (tool.exists() or shutil.which(str(tool))):
            raise SystemExit(f"missing {tool}")
    RUNS.mkdir(parents=True, exist_ok=True)
    print(f"Site Audit on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
