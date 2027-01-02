"""Site Audit service: one URL -> six engines run at once, results and Overview as JSON.

All selected engines run at once, each in its own worker thread driving its tool, so a
full audit finishes in about 2 minutes at the default limits (100 pages). The job
carries one overall percent (0-100) and the Overview numbers (overview.py).

A JSON-only API for the signalor.ai backend (Docker, see Dockerfile):
  POST /api/start, GET /api/job/<id>, POST /api/page-html, GET /health
Settings come from the environment:
  SITE_AUDIT_HOST / SITE_AUDIT_PORT   where to listen (default 127.0.0.1:8040)
  SITE_AUDIT_RUNS_DIR                 where run files go (default ./runs)
  SITE_AUDIT_TOKEN                    when set, /api requires "Authorization: Bearer <token>"
  SITE_AUDIT_MAX_RUNNING              audits at once; more get 429 (default 1, 0 = no limit)
"""

from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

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
# JSON-only API: responses are fixed bytes or json.dumps output, never file content.
NOT_FOUND = b'{"error":"not found"}'
UNAUTHORIZED = b'{"error":"unauthorized"}'
DEFAULT_MAX_PAGES = 100
MAX_PAGES_LIMIT = 1000  # the largest plan reads 1,000 pages
DEFAULT_PROMPTS = 4
MAX_PROMPTS = 50  # as prompt_rank.MAX_PROMPTS: the largest plan tracks 50
JOBS: dict[str, dict] = {}
JOB_ID = re.compile(r"[0-9a-f]{10}")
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
        "live": engines.live(job, RUNS / job["id"]),
        "finished": finished,
        "elapsed": job.get("seconds", round(time.time() - job["started_at"], 1)),
        "overview": overview.build(job, prompts, previous_prompts(job) if prompts else None),
    }


def previous_prompts(job: dict) -> dict | None:
    """Prompt Rank's results from the run the caller named as this brand's previous one.

    Only that run: picking "the latest earlier run on the same site" compared a brand's
    first analysis with another account's analysis of the same website.
    """
    if job["id"] in PREVIOUS:
        return PREVIOUS[job["id"]]
    found = None
    prev_id = (job.get("options") or {}).get("previous_job") or ""
    if prev_id:
        try:
            data = json.loads((RUNS / prev_id / "prompts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get("status") == "done":
            found = data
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
        if path == "/health":
            return self._send(200, b'{"ok":true}')
        if not path.startswith("/api/job/"):
            return self._send(404, NOT_FOUND)
        if not self._authorized():
            return self._send(401, UNAUTHORIZED)
        job = JOBS.get(path.rsplit("/", 1)[-1])
        if not job:
            return self._send(404, NOT_FOUND)
        return self._send(200, json.dumps(snapshot(job)).encode())

    def _render(self) -> None:
        """POST /api/render {url} -> {"html", "url"}: the page after its scripts ran (Page Enhancer).
        403 {"error": "blocked"} when bot protection turned the browser away."""
        import renderer  # Playwright loads only in the service, not in unit tests

        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._send(400, b'{"error":"invalid JSON"}')
        url = (body.get("url") or "").strip() if isinstance(body, dict) else ""
        if not url.startswith(("http://", "https://")) or "." not in (urlparse(url).hostname or ""):
            return self._send(400, b'{"error":"send a full page URL"}')
        try:
            html, final = page_renderer().render(url)
        except renderer.RenderBlocked:
            return self._send(403, b'{"error":"blocked"}')
        except renderer.RenderError as exc:
            return self._send(502, json.dumps({"error": str(exc)}).encode())
        return self._send(200, json.dumps({"html": html, "url": final}).encode())

    def _page_html(self) -> None:
        """POST /api/page-html {url} -> {"html": ...}: one page's content, for the Page Enhancer."""
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._send(400, b'{"error":"invalid JSON"}')
        url = (body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or "." not in (urlparse(url).hostname or ""):
            return self._send(400, b'{"error":"send a full page URL"}')
        try:
            html = engines.page_html(url)
        except Exception:  # noqa: BLE001 - any tool failure is "could not read"
            return self._send(502, b'{"error":"the page could not be read"}')
        return self._send(200, json.dumps({"html": html}).encode())

    def do_POST(self) -> None:
        if self.path not in ("/api/start", "/api/page-html", "/api/render"):
            return self._send(404, NOT_FOUND)
        if not self._authorized():
            return self._send(401, UNAUTHORIZED)
        if self.path == "/api/page-html":
            return self._page_html()
        if self.path == "/api/render":
            return self._render()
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
            "max_pages": max(1, min(int(body.get("max_pages") or DEFAULT_MAX_PAGES), MAX_PAGES_LIMIT)),
            "prompts": max(1, min(int(body.get("prompts") or DEFAULT_PROMPTS), MAX_PROMPTS)),
            # The user's own prompts (onboarding); Prompt Rank asks these instead of writing new ones.
            "custom_prompts": [p for p in body.get("custom_prompts") or [] if isinstance(p, str)][
                :MAX_PROMPTS
            ],
            # The brand's previous job, for the changes columns; a job id or nothing.
            "previous_job": previous_job_id(body.get("previous_job")),
            # What the owner set for the brand: its market and the competitors to measure.
            "market": str(body.get("market") or "")[:60],
            "competitors": clean_rivals(body.get("competitors")),
        }
        self._send(200, json.dumps({"id": start(url, selected, opts)}).encode())

    def log_message(self, *args) -> None:
        pass


def clean_rivals(raw: object) -> list[dict]:
    """[{name, domain}] from the request, at most 10, names required."""
    out = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"].strip():
            domain = row.get("domain") if isinstance(row.get("domain"), str) else ""
            out.append({"name": row["name"].strip()[:120], "domain": domain.strip().lower()[:120]})
    return out[:10]


_RENDERER = None
_RENDERER_LOCK = threading.Lock()


def page_renderer():
    """The one shared browser front; one page at a time while an audit runs."""
    import renderer

    global _RENDERER
    with _RENDERER_LOCK:
        if _RENDERER is None:
            _RENDERER = renderer.Renderer(busy=lambda: running_count() > 0)
        return _RENDERER


def previous_job_id(value: object) -> str:
    """A job id as start() makes them (10 hex characters), else ""; it becomes a folder name."""
    text = value if isinstance(value, str) else ""
    return text if JOB_ID.fullmatch(text) else ""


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
    print(f"Site Audit listening on {HOST}:{PORT}", flush=True)
    # Plain HTTP by design: reachable only on the private Docker network (no published port).
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()  # NOSONAR
