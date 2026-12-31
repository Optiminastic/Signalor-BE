"""The audit engines. Each runs a separate, unmodified tool and stores what it reported.

Every runner gets (part, url, folder, options) and fills `part` with its results:
part = {"status": "running" | "done" | "error", "seconds": float, "error": str, ...results}
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
# Tool locations come from the environment (the Docker image sets them); the defaults are
# the names on PATH, which is how the Linux image installs them.
CODOSEO = Path(os.getenv("CODOSEO_BIN", "codoseo"))
CODOSEO_CHECKS = json.loads((HERE / "codoseo_checks.json").read_text(encoding="utf-8"))
GEO = Path(os.getenv("GEO_BIN", "geo"))
SITEONE = Path(os.getenv("SITEONE_BIN", "siteone-crawler"))
UNLIGHTHOUSE = Path(os.getenv("UNLIGHTHOUSE_BIN", "unlighthouse-ci"))
UNLIGHTHOUSE_CONFIG = HERE / "unlighthouse.config.js"
PROMPT_RANK = os.getenv("PROMPT_RANK_URL", "http://localhost:8020")
LIBRECRAWL = os.getenv("LIBRECRAWL_URL", "http://localhost:5000")

TIMEOUT_SEC = 1200
POLL_SEC = 3
CRAWL_RPS = 3  # polite default for every crawler that takes a rate
# SiteOne: 500 URLs at 10 requests/s (5 workers) finishes in about a minute. Faster than the
# others, so small shops (e.g. Shopify) may rate-limit it sooner.
SITEONE_MAX_URLS = 500  # about a minute; keeps the whole audit under 2 minutes
SITEONE_RPS = 10
SITEONE_WORKERS = 5
LIBRECRAWL_START_GRACE_SEC = 30  # a crawl that has not started by then never will
LIBRECRAWL_DELAY_SEC = 0.5
# What a browser sends for an image. LibreCrawl asks for "*/*", and some CDNs and image servers
# answer that with 406 although the image loads fine, which read as a broken image. The trailing
# wildcard keeps every page acceptable, so this one header is safe for the whole crawl.
IMAGE_ACCEPT = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
LIBRECRAWL_BUDGET_SEC = 75  # then stop and keep the partial results (keeps the audit under 2 min)
LIBRECRAWL_STOP_POLLS = 15  # seconds to wait for a stopped crawl to wind down
LIGHTHOUSE_BUDGET_SEC = 100  # then stop and keep the pages already tested
GEO_BUDGET_SEC = 100  # GEO audits one page; slow sites (e.g. lenovo.com) take ~100 s
# Statuses that mean "the server refused the crawler", not "the page is broken".
REFUSED_STATUSES = {401, 403, 406, 429, 999}


def timed(runner):
    """Run, record seconds, and turn any exception into an error the page can show."""

    def wrapper(part: dict, *args) -> None:
        started = time.monotonic()
        part["started_at"] = time.time()  # lets the page show a live timer
        try:
            runner(part, *args)
            part["status"] = "done"
        except Exception as exc:  # noqa: BLE001 - shown on the page
            part.update(status="error", error=f"{type(exc).__name__}: {str(exc)[:500]}")
        part["seconds"] = round(time.monotonic() - started, 1)

    return wrapper


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SEC, **kw
    )


PAGE_HTML_TIMEOUT_SEC = 60
PAGE_HTML_MAX_BYTES = 5_000_000


def page_html(url: str) -> str:
    """One page's HTML as SiteOne sees it, with scripts and styles stripped.

    The Page Enhancer reads a brand page's content through here when the backend's
    own reader is turned away: SiteOne fetches it the same way it does in every audit.
    """
    with tempfile.TemporaryDirectory(prefix="page-html-") as tmp:
        out = Path(tmp) / "site"
        cmd = [
            str(SITEONE),
            f"--url={url}",
            "--single-page",
            f"--offline-export-dir={out}",
            "--disable-images",
            "--disable-styles",
            "--disable-javascript",
            "--disable-fonts",
            "--disable-files",
            "--timeout=15",
            "--output-text-file=",
            "--http-cache-dir=off",
        ]
        subprocess.run(cmd, capture_output=True, cwd=tmp, timeout=PAGE_HTML_TIMEOUT_SEC)
        pages = sorted(out.rglob("*.html"), key=lambda f: len(f.relative_to(out).parts))
        if not pages:
            raise RuntimeError("the page could not be read")
        return pages[0].read_bytes()[:PAGE_HTML_MAX_BYTES].decode("utf-8", errors="replace")


# ── CodoSEO ────────────────────────────────────────────────────────────────


@timed
def codoseo(part: dict, url: str, folder: Path, opts: dict) -> None:
    out = folder / "codoseo.json"
    proc = _run(
        [
            str(CODOSEO),
            "crawl",
            url,
            "--rps",
            str(CRAWL_RPS),
            "--max-pages",
            str(opts["max_pages"]),
            "--format",
            "json",
            "-o",
            str(out),
        ]
    )
    if not out.exists():
        raise RuntimeError((proc.stderr or proc.stdout or "no report written")[-400:])
    data = json.loads(out.read_text(encoding="utf-8"))
    pages = []
    for p in data["snapshot"]["pages"]:
        f = p.get("fields") or {}
        bits = int(p.get("issues") or 0)
        pages.append(
            {
                "url": p["url"],
                "status": p["status"],
                "error": p.get("error"),
                "indexability": p["indexability"],
                "content_type": (p.get("content_type") or "").split(";")[0],
                "depth": p.get("depth"),
                "in_sitemap": p.get("in_sitemap"),
                "response_ms": p.get("response_ms"),
                "size_bytes": p.get("size_bytes"),
                "inlinks": p.get("inlinks"),
                "redirect_chain": p.get("redirect_chain") or [],
                "redirect_target": p.get("redirect_target"),
                "title": f.get("title"),
                "meta_description": f.get("meta_description"),
                "h1": f.get("h1") or [],
                "canonical": f.get("canonical"),
                "word_count": f.get("word_count"),
                # Page issues are a bit set; bit N = Nth check in CodoSEO's registry (its own source).
                "issues": [c["id"] for c in CODOSEO_CHECKS if bits >> c["bit"] & 1],
            }
        )
    part.update(
        report=data["report"],
        pages=pages,
        tool_version=data.get("tool_version"),
        checks={c["id"]: c for c in CODOSEO_CHECKS},
    )


# ── GEO Optimizer ──────────────────────────────────────────────────────────


def final_url(url: str) -> str:
    """Where the URL lands after redirects (http→https, www, trailing slash), or the URL itself.

    GEO Optimizer fetches the page as each AI bot without following redirects, so a redirecting
    start URL makes every bot read "301" instead of what it really gets.
    """
    try:
        resp = requests.get(url, timeout=15, allow_redirects=True, stream=True)
        resp.close()
        return resp.url or url
    except requests.RequestException:
        return url


@timed
def geo(part: dict, url: str, folder: Path, opts: dict) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    url = final_url(url)
    # The JSON and HTML reports are two separate audits; run them side by side, not one after the other.
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(
            pool.map(
                lambda fmt: _run_with_budget(
                    [
                        str(GEO),
                        "audit",
                        "--url",
                        url,
                        "--format",
                        fmt,
                        "--output",
                        str(folder / f"geo.{fmt}"),
                    ],
                    GEO_BUDGET_SEC,
                    env=env,
                ),
                ("json", "html"),
            )
        )
    report = folder / "geo.json"
    if not report.exists():
        reason = "stopped at the time budget" if runs[0][0] is None else f"exit {runs[0][0]}"
        raise RuntimeError(f"GEO Optimizer wrote no report ({reason})")
    part.update(
        report=json.loads(report.read_text(encoding="utf-8")),
        html="geo.html" if (folder / "geo.html").exists() else None,
    )


# ── SiteOne ────────────────────────────────────────────────────────────────


@timed
def siteone(part: dict, url: str, folder: Path, opts: dict) -> None:
    out_json, out_html = folder / "siteone.json", folder / "siteone.html"
    proc = _run(
        [
            str(SITEONE),
            f"--url={url}",
            f"--workers={SITEONE_WORKERS}",
            f"--max-reqs-per-sec={SITEONE_RPS}",
            "--timeout=15",
            # SiteOne counts images, scripts and CSS as URLs too. 500 URLs at 10/s = under a minute.
            f"--max-visited-urls={SITEONE_MAX_URLS}",
            f"--output-json-file={out_json}",
            f"--output-html-report={out_html}",
            "--output-text-file=",
            "--http-cache-dir=off",
        ],
        # SiteOne creates ./tmp in its working directory; the run folder is writable.
        cwd=str(folder),
    )
    if not out_json.exists():
        raise RuntimeError((proc.stderr or proc.stdout or "no report written")[-400:])
    d = json.loads(out_json.read_text(encoding="utf-8"))
    q = d["qualityScores"]
    part.update(
        overall=q["overall"]["score"],
        label=q["overall"]["label"],
        categories=[
            {"name": c["name"], "score": c["score"], "label": c["label"], "deductions": c["deductions"]}
            for c in q["categories"]
        ],
        findings=[i for i in d["summary"]["items"]],
        stats={
            k: d["stats"].get(k)
            for k in (
                "countByStatus",
                "totalUrls",
                "totalSizeFormatted",
                "totalRequestsTimesAvg",
                "totalRequestsTimesMax",
            )
        },
        html="siteone.html" if out_html.exists() else None,
    )


# ── Lighthouse (Unlighthouse) ──────────────────────────────────────────────

LH_JSON = re.compile(r"window\.__LIGHTHOUSE_JSON__\s*=\s*(\{.*?\});\s*</script>", re.S)
LH_MODES = ("binary", "numeric", "metricSavings")


@timed
def lighthouse(part: dict, url: str, folder: Path, opts: dict) -> None:
    out = folder / "unlighthouse"
    returncode, log = _run_with_budget(
        # A Windows .cmd shim has to go through cmd; on Linux the binary runs directly.
        (["cmd", "/c"] if WINDOWS else [])
        + [
            str(UNLIGHTHOUSE),
            "--site",
            url,
            "--mobile",
            "--reporter",
            "jsonExpanded",
            "--config-file",
            str(UNLIGHTHOUSE_CONFIG),
            "--output-path",
            str(out),
        ],
        LIGHTHOUSE_BUDGET_SEC,
        cwd=str(folder),
    )
    log = re.sub(r"\x1b\[[0-9;]*m", "", log)
    (folder / "unlighthouse.log").write_text(log, encoding="utf-8")
    result = out / "ci-result.json"
    if not result.exists():
        # Stopped at the budget, or crashed before its summary: the pages it finished have
        # Lighthouse's own reports.
        pages = _pages_from_reports(out)
        if not pages:
            if returncode is None:
                raise RuntimeError(
                    f"No page finished within the {LIGHTHOUSE_BUDGET_SEC}-second budget: this "
                    "site's pages are too slow to test in time."
                )
            tail = " | ".join(line.strip() for line in log.splitlines() if line.strip())[-500:]
            raise RuntimeError(f"Unlighthouse wrote no results (exit {returncode}). Last output: {tail}")
        part.update(partial=True, routes=pages, failed=_failed_audits(out), summary=_average(pages))
        return
    d = json.loads(result.read_text(encoding="utf-8"))
    routes = []
    for r in d["routes"]:
        m = r.get("metrics") or {}
        routes.append(
            {
                "path": r["path"],
                "score": r.get("score"),
                "categories": {
                    k: (v.get("score") if isinstance(v, dict) else v) for k, v in r["categories"].items()
                },
                "lcp": (m.get("largest-contentful-paint") or {}).get("displayValue"),
                "tbt": (m.get("total-blocking-time") or {}).get("displayValue"),
                "cls": (m.get("cumulative-layout-shift") or {}).get("displayValue"),
                "report": _lighthouse_report_path(out, r["path"]),
            }
        )
    part.update(
        summary={k: v.get("averageScore") for k, v in d["summary"]["categories"].items()},
        routes=routes,
        failed=_failed_audits(out),
    )


def _run_with_budget(cmd: list[str], budget_sec: int, **kw) -> tuple[int | None, str]:
    """Run a command; past the budget, kill its whole process tree. Returns (exit code or None, output).

    subprocess.run's timeout only kills the direct child, leaving Node and Chrome running, so
    the tree is killed: taskkill on Windows, the process group on Linux.
    """
    group = {} if WINDOWS else {"start_new_session": True}  # own group, so killpg reaches Chrome
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **group,
        **kw,
    )
    try:
        output, _ = proc.communicate(timeout=budget_sec)
        return proc.returncode, output or ""
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        output, _ = proc.communicate()
        return None, output or ""


def _kill_tree(proc: subprocess.Popen) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # pgid == pid: started with start_new_session
    except ProcessLookupError:
        pass  # already gone


def _pages_from_reports(out: Path) -> list[dict]:
    """Per-page results read straight from each finished page's Lighthouse report."""
    pages = []
    for f in sorted((out / "reports").rglob("lighthouse.html")):
        m = LH_JSON.search(f.read_text(encoding="utf-8", errors="replace"))
        if not m:
            continue
        data = json.loads(m.group(1))
        audits = data["audits"]
        page_url = data.get("finalDisplayedUrl") or data.get("requestedUrl") or ""
        pages.append(
            {
                "path": "/" + str(f.parent.relative_to(out / "reports")).replace("\\", "/").strip("./"),
                "score": None,
                "categories": {k: v.get("score") for k, v in data["categories"].items()},
                "lcp": (audits.get("largest-contentful-paint") or {}).get("displayValue"),
                "tbt": (audits.get("total-blocking-time") or {}).get("displayValue"),
                "cls": (audits.get("cumulative-layout-shift") or {}).get("displayValue"),
                "report": f.relative_to(out.parent).as_posix(),
                "url": page_url,
            }
        )
    return pages


def _average(pages: list[dict]) -> dict:
    out = {}
    for cat in ("performance", "accessibility", "best-practices", "seo"):
        vals = [p["categories"][cat] for p in pages if isinstance(p["categories"].get(cat), (int, float))]
        out[cat] = sum(vals) / len(vals) if vals else None
    return out


def _lighthouse_report_path(out: Path, path: str) -> str | None:
    f = (
        out / "reports" / path.strip("/") / "lighthouse.html"
        if path.strip("/")
        else out / "reports" / "lighthouse.html"
    )
    return f.relative_to(out.parent).as_posix() if f.exists() else None


def _failed_audits(out: Path) -> list[dict]:
    """Lighthouse audits that failed (score < 0.9), grouped across pages, with Lighthouse's own fix text."""
    grouped: dict[str, dict] = {}
    for f in (out / "reports").rglob("lighthouse.html"):
        m = LH_JSON.search(f.read_text(encoding="utf-8", errors="replace"))
        if not m:
            continue
        data = json.loads(m.group(1))
        page = data.get("finalDisplayedUrl") or data.get("requestedUrl")
        cat_of = {ref["id"]: cat["title"] for cat in data["categories"].values() for ref in cat["auditRefs"]}
        for audit_id, a in data["audits"].items():
            score = a.get("score")
            if (
                not isinstance(score, (int, float))
                or score >= 0.9
                or a.get("scoreDisplayMode") not in LH_MODES
            ):
                continue
            g = grouped.setdefault(
                audit_id,
                {
                    "id": audit_id,
                    "title": a["title"].replace("`", ""),
                    "category": cat_of.get(audit_id, ""),
                    "pages": [],
                    "examples": [],
                    "fix": re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", a.get("description", "")),
                },
            )
            g["pages"].append(page)
            if a.get("displayValue") and len(g["examples"]) < 4:
                g["examples"].append(f"{page}: {a['displayValue']}")
    return sorted(grouped.values(), key=lambda g: -len(g["pages"]))


# ── LibreCrawl (its local web app's API) ───────────────────────────────────


def _with_accept(headers_text: str) -> str:
    """Header lines for LibreCrawl, with the image Accept added unless one is already set."""
    lines = [ln for ln in (headers_text or "").splitlines() if ln.strip()]
    if not any(ln.split(":", 1)[0].strip().lower() == "accept" for ln in lines):
        lines.append(f"Accept: {IMAGE_ACCEPT}")
    return "\n".join(lines)


def librecrawl_settings(settings: dict, max_pages: int) -> dict:
    """LibreCrawl's settings for one audit crawl, without changing the ones passed in."""
    out = dict(settings)
    # LibreCrawl's default limit is 5 million URLs; cap this session's crawl at the page budget.
    out["maxUrls"] = max_pages
    # Its 1 s delay per worker (5 workers) made a 200-page site take ~3.5 minutes, mostly link
    # checks. 0.5 s is about 10 requests/s, the same pace as SiteOne.
    out["crawlDelay"] = LIBRECRAWL_DELAY_SEC
    out["customHeaders"] = _with_accept(out.get("customHeaders", ""))
    return out


@timed
def librecrawl(part: dict, url: str, folder: Path, opts: dict) -> None:
    s = requests.Session()
    s.get(LIBRECRAWL + "/", timeout=20)
    settings = s.get(LIBRECRAWL + "/api/get_settings", timeout=20).json()
    settings = librecrawl_settings(settings.get("settings", settings), opts["max_pages"])
    saved = s.post(LIBRECRAWL + "/api/save_settings", json=settings, timeout=20).json()
    if not saved.get("success"):
        raise RuntimeError(
            f"could not set LibreCrawl's URL limit: {saved.get('message') or saved.get('error')}"
        )
    started = s.post(LIBRECRAWL + "/api/start_crawl", json={"url": url}, timeout=30).json()
    if not started.get("success", True):
        raise RuntimeError(started.get("error") or "LibreCrawl refused to start")
    began = time.monotonic()
    deadline = began + TIMEOUT_SEC
    seen_running = False
    while time.monotonic() < deadline:
        time.sleep(POLL_SEC)
        st = s.get(LIBRECRAWL + "/api/crawl_status", timeout=60).json()
        part["progress"] = {"urls": len(st.get("urls") or []), "issues": len(st.get("issues") or [])}
        if st.get("status") == "running":
            seen_running = True
            if time.monotonic() - began > LIBRECRAWL_BUDGET_SEC:
                # Big sites spend minutes checking every link found; keep what is crawled so far.
                s.post(LIBRECRAWL + "/api/stop_crawl", timeout=30)
                part["partial"] = True
                st = _librecrawl_after_stop(s, st)
                break
        elif seen_running or st.get("status") == "completed":
            break
        elif time.monotonic() - began > LIBRECRAWL_START_GRACE_SEC:
            raise RuntimeError(
                f"LibreCrawl never started crawling (status '{st.get('status')}'). "
                "Check the LibreCrawl window, and that the disk has free space."
            )
    else:
        raise RuntimeError("LibreCrawl did not finish in time")
    (folder / "librecrawl.json").write_text(json.dumps(st), encoding="utf-8")
    urls = st.get("urls") or []
    status_of = {u["url"]: u.get("status_code") for u in urls}
    issues: dict[str, dict] = {}
    for i in st.get("issues") or []:
        g = issues.setdefault(
            i["issue"],
            {
                "issue": i["issue"],
                "type": i.get("type"),
                "category": i.get("category"),
                "pages": [],
                "examples": [],
                "refused": 0,
                "refused_pages": [],
            },
        )
        g["pages"].append(i["url"])
        # Reported as-is, but marked when the server refused us (rate limit / bot block)
        # rather than the URL being broken; signalor.ai drops those pages.
        if _refused(i, status_of.get(i["url"])):
            g["refused"] += 1
            g["refused_pages"].append(i["url"])
        if len(g["examples"]) < 4:
            g["examples"].append(f"{i['url']}: {str(i.get('details', ''))[:180]}")
    part.update(
        urls=len(urls),
        status_counts=dict(Counter(str(u.get("status_code")) for u in urls)),
        issues=sorted(
            issues.values(), key=lambda g: ({"error": 0, "warning": 1}.get(g["type"], 2), -len(g["pages"]))
        ),
    )


def _refused(issue: dict, page_status: int | None) -> bool:
    """The page itself was refused, or every status the issue cites is a refusal.

    "2 links to broken external URLs: linkedin.com/... (429)" is LinkedIn rate-limiting the
    crawler, not a broken link; one real 404 among them keeps the issue.
    """
    if page_status in REFUSED_STATUSES:
        return True
    cited = {int(code) for code in re.findall(r"\((\d{3})\)", str(issue.get("details") or ""))}
    return bool(cited) and cited <= REFUSED_STATUSES


def _librecrawl_after_stop(s: requests.Session, last: dict) -> dict:
    """The final status once a stopped crawl has wound down (or the last one seen)."""
    for _ in range(LIBRECRAWL_STOP_POLLS):
        time.sleep(1)
        st = s.get(LIBRECRAWL + "/api/crawl_status", timeout=60).json()
        if st.get("status") != "running":
            return st
        last = st
    return last


# ── Prompts (Prompt Rank, its local API) ───────────────────────────────────


@timed
def prompts(part: dict, url: str, folder: Path, opts: dict) -> None:
    job = requests.post(
        PROMPT_RANK + "/api/start",
        json={
            "url": url,
            "prompts": opts["prompts"],
            "custom_prompts": opts.get("custom_prompts") or [],
            "market": opts.get("market") or "",
            "competitors": opts.get("competitors") or [],
        },
        timeout=30,
    ).json()
    if "id" not in job:
        raise RuntimeError(job.get("error") or "Prompt Rank refused to start")
    deadline = time.monotonic() + TIMEOUT_SEC
    while time.monotonic() < deadline:
        time.sleep(POLL_SEC)
        st = requests.get(f"{PROMPT_RANK}/api/job/{job['id']}", timeout=30).json()
        part["progress"] = {
            "done": st.get("done"),
            "total": st.get("total"),
            "step": st.get("step"),
            "spent": sum(r["usd"] for r in st.get("ledger") or []),
        }
        if st.get("status") == "error":
            raise RuntimeError(st.get("step"))
        if st.get("status") == "done":
            break
    else:
        raise RuntimeError("Prompt Rank did not finish in time")
    (folder / "prompts.json").write_text(json.dumps(st), encoding="utf-8")
    part["result"] = {
        k: st.get(k)
        for k in (
            "brand",
            "domain",
            "category",
            "market",
            "rivals_given",
            "engines",
            "prompts",
            "summary",
            "costs",
        )
    }


RUNNERS = {
    "codoseo": codoseo,
    "siteone": siteone,
    "librecrawl": librecrawl,
    "lighthouse": lighthouse,
    "geo": geo,
    "prompts": prompts,
}


# ── Progress (one 0-100% bar for the whole audit) ──────────────────────────

# Typical seconds per engine at the default limits (100 pages, 6 Lighthouse pages).
# They weight each engine in the overall bar, and drive it for engines that report nothing.
EXPECTED_SEC = {"codoseo": 40, "siteone": 60, "librecrawl": 60, "lighthouse": 70, "geo": 20, "prompts": 60}
LIGHTHOUSE_PAGES = 6  # must match scanner.maxRoutes in unlighthouse.config.js
RUNNING_CAP = 0.95  # a running engine never shows as finished


def _lighthouse_done(folder: Path) -> int | None:
    """Pages Lighthouse has finished; None before it writes anything."""
    reports = folder / "unlighthouse" / "reports"
    return sum(1 for _ in reports.rglob("lighthouse.html")) if reports.exists() else None


def _measured_fraction(name: str, part: dict, folder: Path, opts: dict) -> float | None:
    """Real progress, for engines that expose a count; None when there is nothing to count."""
    prog = part.get("progress") or {}
    if name == "librecrawl" and prog.get("urls") is not None:
        return prog["urls"] / opts["max_pages"]
    if name == "prompts" and prog.get("total"):
        return (prog.get("done") or 0) / prog["total"]
    if name == "lighthouse":
        done = _lighthouse_done(folder)
        return None if done is None else done / LIGHTHOUSE_PAGES
    return None


def fraction(name: str, part: dict, folder: Path, opts: dict) -> float:
    status = part.get("status")
    if status in ("done", "error"):
        return 1.0
    if status != "running" or not part.get("started_at"):
        return 0.0
    by_time = (time.time() - part["started_at"]) / EXPECTED_SEC[name]
    measured = _measured_fraction(name, part, folder, opts)
    return min(RUNNING_CAP, by_time if measured is None else measured)


def live(job: dict, folder: Path) -> dict[str, dict]:
    """Each engine's own progress, for the analysing screen.

    `done` and `total` only when they are really counted: an engine that reports nothing
    has a time-based `fraction` and no counts.
    """
    out = {}
    for name in job["engines"]:
        part = job[name]
        entry = {"fraction": round(fraction(name, part, folder, job["options"]), 2)}
        counted = part.get("progress") or {}
        if name == "librecrawl" and counted.get("urls") is not None:
            entry["done"] = counted["urls"]
        elif name == "prompts" and counted.get("total"):
            entry.update(done=counted.get("done") or 0, total=counted["total"])
        elif name == "lighthouse":
            entry["done"] = _lighthouse_done(folder)
        out[name] = entry
    return out


def overall_percent(job: dict, folder: Path) -> int:
    selected = job["engines"]
    total = sum(EXPECTED_SEC[n] for n in selected)
    done = sum(EXPECTED_SEC[n] * fraction(n, job[n], folder, job["options"]) for n in selected)
    return round(100 * done / total) if total else 100
