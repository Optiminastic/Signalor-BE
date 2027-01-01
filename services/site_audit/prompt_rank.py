"""Prompt Rank: type a website -> buyer prompts -> fan-out searches -> positions.

1. Read the site (title, description, headings, text).
2. One LLM call writes buyer prompts, and for each prompt the searches an AI
   engine would fan out to.
3. Each prompt is asked to the answer engines (web search on). A second cheap
   call lists the brands each answer recommends, in order, so we know the site's
   position. Cited URLs show whether the site itself was a source.
4. (Removed) Fan-out searches are no longer checked on Google: only AI answers count.

Local only (127.0.0.1). Keys come from the environment (see start.ps1), never from files here.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

PORT = int(os.getenv("PROMPT_RANK_PORT", "8020"))  # always 127.0.0.1: only the Site Audit calls it
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
SERPER_URL = "https://google.serper.dev/search"
WORKER_MODEL = os.getenv(
    "PROMPT_RANK_WORKER_MODEL", "google/gemini-3.6-flash"
)  # writes prompts, reads answers
# Same models and search settings as signalor.ai's prompt tracking.
ENGINES = {
    "ChatGPT": {"model": "openai/gpt-4.1-mini", "search": "native"},
    "Claude": {"model": "anthropic/claude-haiku-4.5", "search": "native"},
    "Gemini": {"model": os.getenv("PROMPT_RANK_GEMINI_MODEL", "google/gemini-3.6-flash"), "search": "exa"},
    "Perplexity": {"model": "perplexity/sonar", "search": None},
}
DEFAULT_PROMPTS = 6
# The most prompts one run asks: the largest plan tracks 50. It was 12, so a plan that sells 20
# or 50 prompts could never have them all asked.
MAX_PROMPTS = 50
FANOUT_PER_PROMPT = 4
ANSWER_TIMEOUT = 60
# Answers asked at once. 50 prompts on 4 engines is 200 answers; at 8 at a time that ran past the
# backend's 10-minute wait, so more go side by side. They are network calls and cost no memory.
PARALLEL = 16
ANSWER_TEXT_MAX = 6000  # the answer as signalor.ai's Prompt Tracker shows it ("read every answer")
# Serper bills per credit; one 10-result search is 1 credit. This is the per-credit price of
# Serper's standard pack ($50 for 50,000). Set SERPER_USD_PER_CREDIT to your plan's price.
SERPER_USD_PER_CREDIT = float(os.getenv("SERPER_USD_PER_CREDIT", "0.001"))
JOBS: dict[str, dict] = {}


# ── helpers ────────────────────────────────────────────────────────────────


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


class Ledger:
    """Every paid request in one run: what it was, which model, tokens and dollars."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._lock = threading.Lock()

    def add(
        self,
        step: str,
        who: str,
        usd: float,
        tokens_in: int = 0,
        tokens_out: int = 0,
        estimate: bool = False,
        prompt: int | None = None,
    ) -> float:
        with self._lock:
            self.rows.append(
                {
                    "step": step,
                    "who": who,
                    "usd": usd,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "estimate": estimate,
                    "prompt": prompt,
                }
            )
        return usd


def _openrouter(
    model: str,
    messages: list[dict],
    ledger: Ledger,
    step: str,
    who: str,
    search: str | None = None,
    json_mode: bool = False,
    prompt: int | None = None,
) -> tuple[dict, float]:
    """One OpenRouter call. Returns (response, cost in USD as billed by OpenRouter, web search included)."""
    payload: dict = {"model": model, "messages": messages, "temperature": 0.2, "usage": {"include": True}}
    if search:
        payload["plugins"] = [{"id": "web", "engine": search}]
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    resp = requests.post(
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
            "X-Title": "prompt-rank (local test)",
        },
        json=payload,
        timeout=ANSWER_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    usage = data.get("usage") or {}
    usd = ledger.add(
        step,
        who,
        float(usage.get("cost") or 0),
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
        prompt=prompt,
    )
    return data, usd


def _text_and_citations(data: dict) -> tuple[str, list[str]]:
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    urls = [a["url_citation"]["url"] for a in msg.get("annotations") or [] if a.get("type") == "url_citation"]
    urls += [u for u in data.get("citations") or [] if isinstance(u, str)]  # Perplexity
    return msg.get("content") or "", list(dict.fromkeys(urls))


def _json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    return json.loads(match.group(0)) if match else {}


# ── steps ──────────────────────────────────────────────────────────────────


def read_site(url: str) -> dict:
    """The homepage's title, description, headings and text.

    Big brands often block bots (403). Then the prompts are written from the domain alone
    (the model knows well-known brands) instead of failing the whole run.
    """
    try:
        resp = requests.get(
            url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (compatible; prompt-rank local test)"}
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        return {
            "url": url,
            "title": "",
            "description": "",
            "headings": [],
            "text": "",
            "note": f"The homepage could not be read ({type(exc).__name__}). Work out the brand from the domain.",
        }
    soup = BeautifulSoup(resp.text, "html.parser")
    meta = soup.find("meta", attrs={"name": "description"})
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return {
        "url": resp.url,
        "title": (soup.title.get_text(strip=True) if soup.title else ""),
        "description": (meta.get("content", "") if meta else ""),
        "headings": [h.get_text(" ", strip=True) for h in soup.find_all(["h1", "h2"])][:12],
        "text": " ".join(soup.get_text(" ", strip=True).split())[:2500],
    }


PROMPT_MAX_CHARS = 300


def clean_prompts(raw: object) -> list[str]:
    """The user's own prompts from a request body: strings only, trimmed, no repeats, capped."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for p in raw:
        text = p.strip()[:PROMPT_MAX_CHARS] if isinstance(p, str) else ""
        if text and text.lower() not in {o.lower() for o in out}:
            out.append(text)
    return out[:MAX_PROMPTS]


def _market_line(market: str) -> str:
    """Tells the model the market the owner chose (it then stops guessing one)."""
    if not market:
        return ""
    return (
        f"The brand's market is {market}: use that as its main market and write for buyers there "
        "(their place names, currency and spelling where it matters).\n"
    )


def clean_rivals(raw: object) -> list[dict]:
    """The owner's competitors [{name, domain}], at most 10."""
    out = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"].strip():
            domain = row.get("domain") if isinstance(row.get("domain"), str) else ""
            out.append({"name": row["name"].strip()[:120], "domain": domain.strip().lower()[:120]})
    return out[:10]


def _given_instruction(site: dict, given: list[str]) -> str:
    return (
        "You help measure how visible a business is in AI answers. From the website below, work out the "
        "brand name, what it sells, its category and its main market (country). Then, for EACH buyer "
        "question listed below, in the same order, give its intent (best/top, comparison, budget, use "
        f"case, local) and the {FANOUT_PER_PROMPT} Google searches an AI engine would run to answer it "
        "(query fan-out): short, specific, the way a search engine is queried. Do not change the questions.\n"
        'Return JSON only: {"brand": str, "category": str, "market": str, "prompts": '
        '[{"prompt": str, "intent": str, "fanout": [str, ...]}]}\n\n'
        f"QUESTIONS: {json.dumps(given)}\n\nWEBSITE: {json.dumps(site)[:4000]}"
    )


def _keep_given(out: dict, given: list[str]) -> dict:
    """The user's questions word for word, each with the fan-out the model wrote for it (if any)."""
    written = [p for p in out.get("prompts", []) if isinstance(p, dict)]
    out["prompts"] = [
        {
            "prompt": text,
            "intent": (written[i].get("intent") if i < len(written) else "") or "",
            "fanout": (written[i].get("fanout") if i < len(written) else []) or [],
        }
        for i, text in enumerate(given)
    ]
    return out


def write_prompts(
    site: dict, count: int, ledger: Ledger, given: list[str] | None = None, market: str = ""
) -> dict:
    """Brand, category, market and the buyer prompts: the user's own when ``given``, else written
    (for ``market`` when the owner chose one)."""
    if given:
        data, _ = _openrouter(
            WORKER_MODEL,
            [{"role": "user", "content": _given_instruction(site, given)}],
            ledger,
            "Fan-out for your prompts",
            WORKER_MODEL,
            json_mode=True,
        )
        return _keep_given(_json(_text_and_citations(data)[0]), given)
    instruction = (
        "You help measure how visible a business is in AI answers. From the website below, work out the "
        "brand name, what it sells, its category and its main market (country). Then write "
        f"{_market_line(market)}"
        f"{count} different questions a real buyer would ask ChatGPT when looking for this kind of product "
        "or service. Do NOT name the brand in the questions. Mix intents: best/top lists, comparisons, "
        "budget, use cases, local where relevant. For each question, list the "
        f"{FANOUT_PER_PROMPT} Google searches an AI engine would run to answer it (query fan-out): short, "
        "specific, the way a search engine is queried.\n"
        'Return JSON only: {"brand": str, "category": str, "market": str, "prompts": '
        '[{"prompt": str, "intent": str, "fanout": [str, ...]}]}\n\n'
        f"WEBSITE: {json.dumps(site)[:4000]}"
    )
    data, _ = _openrouter(
        WORKER_MODEL,
        [{"role": "user", "content": instruction}],
        ledger,
        "Write prompts + fan-out",
        WORKER_MODEL,
        json_mode=True,
    )
    out = _json(_text_and_citations(data)[0])
    out["prompts"] = [p for p in out.get("prompts", []) if p.get("prompt")][:count]
    return out


def ask_engine(engine: str, prompt: str, ledger: Ledger, index: int) -> dict:
    cfg = ENGINES[engine]
    data, usd = _openrouter(
        cfg["model"],
        [{"role": "user", "content": prompt}],
        ledger,
        "Engine answer",
        engine,
        search=cfg["search"],
        prompt=index,
    )
    text, citations = _text_and_citations(data)
    return {"text": text, "citations": citations, "usd": usd}


def rank_in_answer(answer: str, brand: str, domain: str, ledger: Ledger, index: int) -> dict:
    """The brands the answer recommends, in order, and where ours is (1-based, None if absent)."""
    instruction = (
        "List the brands, companies, products or websites this answer RECOMMENDS as an answer to the "
        "question (the options a buyer could choose), in the order they first appear. Leave out names "
        "that are only context, not options: for example the AI assistants or search engines the question "
        "is about, platforms a product runs on (Shopify, WordPress), and the sources being cited. Then say "
        "whether the target brand is among the recommended options and at what position (1 = first). "
        "Match the target by name or domain, ignoring case and small spelling differences. For each "
        "brand, give its official website domain (e.g. netlify.com) if you know it, else null.\n"
        f'Target brand: "{brand}" (domain {domain}).\n'
        'Return JSON only: {"brands": [str, ...], "domains": {"<brand>": "domain.com" or null}, '
        '"target_position": int or null}\n\n'
        f"ANSWER:\n{answer[:6000]}"
    )
    data, usd = _openrouter(
        WORKER_MODEL,
        [{"role": "user", "content": instruction}],
        ledger,
        "Read answer (find position)",
        WORKER_MODEL,
        json_mode=True,
        prompt=index,
    )
    out = _json(_text_and_citations(data)[0])
    pos = out.get("target_position")
    brands = out.get("brands", [])[:15]
    return {
        "brands": brands,
        "domains": _clean_domains(out.get("domains"), brands),
        "position": pos if isinstance(pos, int) and pos > 0 else None,
        "usd": usd,
    }


DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def _clean_domains(raw, brands: list) -> dict:
    """{brand: "domain.com"} for the listed brands only, each a bare, valid-looking host."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name in brands:
        value = raw.get(name)
        if not isinstance(value, str):
            continue
        host = re.sub(r"^https?://", "", value.strip().lower()).split("/")[0].removeprefix("www.")
        if DOMAIN_RE.match(host):
            out[name] = host
    return out


def google_position(query: str, domain: str, market: str, ledger: Ledger, index: int) -> dict:
    gl = "in" if "india" in (market or "").lower() else "us"
    resp = requests.post(
        SERPER_URL,
        headers={"X-API-KEY": os.environ["SERPER_API_KEY"], "Content-Type": "application/json"},
        json={"q": query, "gl": gl, "num": 10},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    credits = int(data.get("credits") or 1)
    usd = ledger.add("Google search", "Serper", credits * SERPER_USD_PER_CREDIT, estimate=True, prompt=index)
    organic = data.get("organic", [])
    position = next((r["position"] for r in organic if _host(r.get("link", "")).endswith(domain)), None)
    top = [_host(r.get("link", "")) for r in organic[:3]]
    return {"query": query, "position": position, "top3": top, "country": gl.upper(), "usd": usd}


# ── job runner ─────────────────────────────────────────────────────────────


def run_job(job: dict, url: str, count: int, engines: list[str], given: list[str] | None = None) -> None:
    ledger = Ledger()
    job["ledger"] = ledger.rows  # shown live while the run goes
    try:
        job["step"] = "Reading the website"
        site = read_site(url)
        domain = _host(site["url"])
        job["step"] = "Writing buyer prompts and fan-out searches"
        chosen = job.get("market_given") or ""
        plan = write_prompts(site, count, ledger, given, chosen)
        brand = plan.get("brand") or domain
        market = chosen or plan.get("market")
        job.update(brand=brand, domain=domain, category=plan.get("category"), market=market)
        job["prompts"] = [{**p, "answers": {}, "google": []} for p in plan["prompts"]]
        # AI answers only: Google search results are not AI answers, so no Serper searches run.
        total = len(job["prompts"]) * len(engines)
        job["total"], job["done"] = total, 0
        job["step"] = "Asking the AI engines"

        def answer_task(index: int, p: dict, engine: str) -> None:
            try:
                ans = ask_engine(engine, p["prompt"], ledger, index)
                ranked = rank_in_answer(ans["text"], brand, domain, ledger, index)
                cited = any(_host(u).endswith(domain) for u in ans["citations"])
                p["answers"][engine] = {
                    **ranked,
                    "cited": cited,
                    "sources": ans["citations"][:8],
                    "excerpt": ans["text"][:ANSWER_TEXT_MAX],
                    "usd_answer": ans["usd"],
                    "usd_read": ranked.pop("usd"),
                }
            except Exception as exc:  # noqa: BLE001 - one failed engine must not stop the run
                p["answers"][engine] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
            job["done"] += 1

        with ThreadPoolExecutor(PARALLEL) as pool:
            for index, p in enumerate(job["prompts"]):
                for engine in engines:
                    pool.submit(answer_task, index, p, engine)
        job["summary"] = summarize(job, engines)
        job["costs"] = cost_breakdown(ledger.rows, len(job["prompts"]))
        job["step"], job["status"] = "Done", "done"
    except Exception as exc:  # noqa: BLE001
        job["status"], job["step"] = "error", f"Failed: {type(exc).__name__}: {str(exc)[:200]}"


def cost_breakdown(rows: list[dict], prompts: int) -> dict:
    """Totals by step, by engine/model and by prompt. Serper rows are estimates (flat price)."""

    def group(key):
        out: dict[str, dict] = {}
        for r in rows:
            k = str(r[key]) if r[key] is not None else "Setup"
            g = out.setdefault(k, {"requests": 0, "usd": 0.0, "tokens_in": 0, "tokens_out": 0})
            g["requests"] += 1
            g["usd"] += r["usd"]
            g["tokens_in"] += r["tokens_in"]
            g["tokens_out"] += r["tokens_out"]
        return out

    total = sum(r["usd"] for r in rows)
    return {
        "total_usd": total,
        "openrouter_usd": sum(r["usd"] for r in rows if not r["estimate"]),
        "serper_usd_estimate": sum(r["usd"] for r in rows if r["estimate"]),
        "requests": len(rows),
        "per_prompt_usd": total / prompts if prompts else 0,
        "by_step": group("step"),
        "by_who": group("who"),
        "by_prompt": group("prompt"),
        "serper_usd_per_credit": SERPER_USD_PER_CREDIT,
    }


def summarize(job: dict, engines: list[str]) -> dict:
    answers = [a for p in job["prompts"] for a in p["answers"].values() if "error" not in a]
    named = [a for a in answers if a["position"]]
    searches = [g for p in job["prompts"] for g in p["google"] if "error" not in g]
    ranked = [g for g in searches if g["position"]]
    competitors: dict[str, int] = {}
    for a in answers:
        for b in dict.fromkeys(a["brands"]):
            competitors[b] = competitors.get(b, 0) + 1
    per_engine = {}
    for e in engines:
        rows = [
            p["answers"].get(e)
            for p in job["prompts"]
            if p["answers"].get(e) and "error" not in p["answers"][e]
        ]
        hits = [r["position"] for r in rows if r["position"]]
        per_engine[e] = {
            "named": len(hits),
            "answers": len(rows),
            "avg_position": round(sum(hits) / len(hits), 1) if hits else None,
        }
    return {
        "answers": len(answers),
        "named": len(named),
        "visibility_pct": round(100 * len(named) / len(answers)) if answers else None,
        "avg_position": round(sum(a["position"] for a in named) / len(named), 1) if named else None,
        "first_place": sum(1 for a in named if a["position"] == 1),
        "cited": sum(1 for a in answers if a["cited"]),
        "searches": len(searches),
        "google_top10": len(ranked),
        "google_avg_position": round(sum(g["position"] for g in ranked) / len(ranked), 1) if ranked else None,
        "per_engine": per_engine,
        "top_brands": sorted(competitors.items(), key=lambda kv: -kv[1])[:12],
        "failed_answers": sum(1 for p in job["prompts"] for a in p["answers"].values() if "error" in a),
    }


# ── http ───────────────────────────────────────────────────────────────────


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            return self._send(
                200, (Path(__file__).parent / "index.html").read_bytes(), "text/html; charset=utf-8"
            )
        if self.path.startswith("/api/job/"):
            job = JOBS.get(self.path.rsplit("/", 1)[-1])
            return self._send(200 if job else 404, json.dumps(job or {"error": "not found"}).encode())
        self._send(404, b'{"error":"not found"}')

    def do_POST(self) -> None:
        if self.path != "/api/start":
            return self._send(404, b'{"error":"not found"}')
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        url = (body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if not _host(url) or "." not in _host(url):
            return self._send(400, b'{"error":"enter a website, e.g. example.com"}')
        count = max(1, min(int(body.get("prompts") or DEFAULT_PROMPTS), MAX_PROMPTS))
        engines = [e for e in body.get("engines") or list(ENGINES) if e in ENGINES] or list(ENGINES)
        job_id = uuid.uuid4().hex[:10]
        JOBS[job_id] = {
            "id": job_id,
            "url": url,
            "status": "running",
            "step": "Starting",
            "done": 0,
            "total": 0,
            "engines": engines,
            "market_given": str(body.get("market") or "")[:60],
            "rivals_given": clean_rivals(body.get("competitors")),
        }
        given = clean_prompts(body.get("custom_prompts"))
        threading.Thread(target=run_job, args=(JOBS[job_id], url, count, engines, given), daemon=True).start()
        self._send(200, json.dumps({"id": job_id}).encode())

    def log_message(self, *args) -> None:  # keep the console quiet
        pass


if __name__ == "__main__":
    for key in ("OPENROUTER_API_KEY", "SERPER_API_KEY"):
        if not os.environ.get(key):
            raise SystemExit(f"{key} is not set; start with start.ps1")
    print(f"Prompt Rank listening on 127.0.0.1:{PORT}")
    # Plain HTTP by design: loopback only, inside the Site Audit container.
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()  # NOSONAR
