"""Tests for overview.py. Run: python -m pytest test_overview.py -q"""

import overview

PROMPTS = {
    "brand": "Signalor",
    "domain": "signalor.ai",
    "engines": ["ChatGPT", "Claude"],
    "prompts": [
        {
            "prompt": "best GEO tools",
            "intent": "best",
            "answers": {
                "ChatGPT": {
                    "position": 2,
                    "brands": ["Otterly.AI", "Signalor"],
                    "cited": True,
                    "sources": ["https://signalor.ai/blog", "https://dev.to/x"],
                },
                "Claude": {
                    "position": None,
                    "brands": ["OtterlyAI", "Profound"],
                    "cited": False,
                    "sources": ["https://dev.to/y"],
                },
            },
            "google": [{"query": "q1", "position": None}, {"query": "q2", "position": 4}],
        },
        {
            "prompt": "how to audit",
            "intent": "how",
            "answers": {
                "ChatGPT": {"position": None, "brands": ["Profound"], "cited": False, "sources": []},
                "Claude": {
                    "position": None,
                    "brands": [],
                    "cited": False,
                    "sources": ["https://reddit.com/r"],
                },
            },
            "google": [{"query": "q3", "position": None}],
        },
    ],
}


def test_brand_key_merges_spellings():
    assert overview.brand_key("Otterly.AI") == overview.brand_key("OtterlyAI") == "otterly"
    assert overview.brand_key("Peec AI") == "peec"


def test_google_search_results_are_not_answers():
    rows = overview.answers(PROMPTS)
    assert all(r["engine"] != "Google" for r in rows)
    assert "Google" not in overview.engines(PROMPTS)


def test_kpis_follow_signalor_formulas():
    rows = overview.answers(PROMPTS)
    rivals = overview.competitors(PROMPTS, rows)
    k = overview.kpis(PROMPTS, rows, rivals)
    assert k["ai_visibility"] == 25.0  # ChatGPT #2 of 4 AI answers (Google search rows never count)
    # 1 naming answer; competitor mentions: Otterly x2, Profound x2
    assert k["share_of_voice"] == round(100 * 1 / (1 + 4), 1)
    # 1 answer cites signalor.ai, out of 4 citations in total
    assert k["citation_share"] == 25.0
    assert k["sentiment"] is None


def test_competitors_exclude_own_brand_and_merge_spellings():
    rows = overview.answers(PROMPTS)
    names = [c["key"] for c in overview.competitors(PROMPTS, rows)]
    assert "signalor" not in names
    assert names.count("otterly") == 1


def test_leaderboard_marks_new_players_without_history():
    rows = overview.answers(PROMPTS)
    board = overview.leaderboard(PROMPTS, rows, overview.competitors(PROMPTS, rows), None)
    assert board[0]["visibility"] >= board[-1]["visibility"]
    assert all(p["change"] is None for p in board)


def test_citation_changes_against_previous_run():
    prev = {**PROMPTS, "prompts": [PROMPTS["prompts"][1]]}  # only reddit cited before
    rows = overview.answers(PROMPTS)
    out = overview.citation_changes(PROMPTS, rows, overview.competitors(PROMPTS, rows), prev)
    by = {s["domain"]: s for s in out["sources"]}
    assert by["dev.to"]["status"] == "new"
    assert by["reddit.com"]["status"] == "decreased"  # 100% before, 25% now
    assert by["signalor.ai"]["is_you"]


def test_site_errors_map_severities_and_sort_worst_first():
    job = {
        "codoseo": {
            "pages": [{"issues": ["http4xx"], "status": 404}, {"issues": ["title_too_long"], "status": 200}],
            "checks": {
                "http4xx": {"severity": "critical", "title": "4xx"},
                "title_too_long": {"severity": "notice", "title": "Long title"},
            },
        },
        "siteone": {
            "findings": [
                {"status": "WARNING", "text": "Missing headers", "aplCode": "security"},
                {"status": "OK", "text": "fine", "aplCode": "x"},
            ]
        },
        "librecrawl": {"issues": [{"issue": "Broken link", "type": "error", "pages": ["a", "b"]}]},
    }
    e = overview.site_errors(job)
    assert e["counts"] == {"critical": 2, "warning": 1, "notice": 1}
    assert e["top"][0]["severity"] == "critical"
    assert e["broken_links"] == 1 and e["security"] == 1 and e["pages_crawled"] == 2


GEO = {
    "report": {
        "score_breakdown": {
            "content": 14,
            "meta": 11,
            "schema": 7,
            "brand_entity": 6,
            "robots": 14,
            "llms": 6,
            "signals": 6,
            "ai_discovery": 3,
        },
        "score_max": {
            "content": 14,
            "meta": 11,
            "schema": 14,
            "brand_entity": 12,
            "robots": 14,
            "llms": 6,
            "signals": 6,
            "ai_discovery": 3,
        },
        "trust_stack": {"technical": {"score": 5, "max_score": 5}, "identity": {"score": 0, "max_score": 5}},
    }
}


def test_score_uses_signalor_weights_over_measured_pillars():
    job = {
        "geo": GEO,
        "siteone": {"overall": 10},
        "codoseo": {"report": {"health_score": 100}, "pages": []},
        "lighthouse": {"summary": {"performance": 1, "best-practices": 1, "seo": 1}},
    }
    s = overview.signalor_score(job, None)
    p = {x["key"]: x["score"] for x in s["pillars"]}
    assert p == {
        "content": 100,
        "schema": 50,
        "eeat": 50,
        "technical": 100,
        "entity": 50,
        "ai_visibility": None,
    }
    # (100*.25 + 50*.10 + 50*.25 + 100*.15 + 50*.15) / .90
    assert s["score"] == round((25 + 5 + 12.5 + 15 + 7.5) / 0.90)
    assert s["missing"] == ["AI visibility"]


def test_score_applies_ai_visibility_cap():
    job = {
        "geo": {
            "report": {
                **GEO["report"],
                "score_breakdown": {**GEO["report"]["score_breakdown"], "brand_entity": 0},
            }
        },
        "siteone": {"overall": 10},
        "codoseo": {"report": {"health_score": 100}, "pages": []},
    }
    s = overview.signalor_score(job, PROMPTS)  # brand named in 1 of 4 AI answers
    p = {x["key"]: x["score"] for x in s["pillars"]}
    assert p["entity"] == 0 and p["ai_visibility"] == 25  # entity from the site's signals only
    s0 = overview.signalor_score(job, {**PROMPTS, "prompts": [PROMPTS["prompts"][1]]})
    assert s0["score"] <= 50 and s0["caps"]


def test_crawler_blocked_when_most_pages_refused():
    assert overview.crawler_blocked(
        {"codoseo": {"pages": [{"status": 403}, {"status": 403}, {"status": 200}]}}
    )
    assert not overview.crawler_blocked({"codoseo": {"pages": [{"status": 200}]}})


def test_build_without_prompts_still_has_errors():
    out = overview.build({}, None, None)
    assert "errors" in out and "kpis" not in out


def test_competitor_domains_from_answers_then_cited_sites():
    prompts = {
        **PROMPTS,
        "prompts": [
            {
                **PROMPTS["prompts"][0],
                "answers": {
                    "ChatGPT": {
                        **PROMPTS["prompts"][0]["answers"]["ChatGPT"],
                        "domains": {"Otterly.AI": "otterly.ai"},
                    },
                    "Claude": {
                        **PROMPTS["prompts"][0]["answers"]["Claude"],
                        "sources": ["https://profound.com/blog"],
                    },
                },
            },
            PROMPTS["prompts"][1],
        ],
    }
    rows = overview.answers(prompts)
    by = {c["key"]: c["domain"] for c in overview.competitors(prompts, rows)}
    assert by["otterly"] == "otterly.ai"  # reported by the answer
    assert by["profound"] == "profound.com"  # fallback: a cited site named like the brand
    board = overview.leaderboard(prompts, rows, overview.competitors(prompts, rows), None)
    assert next(p for p in board if p["is_you"])["domain"] == "signalor.ai"


def _one_answer(brands: list[str], domains: dict | None = None) -> dict:
    """A brand whose saved name is longer than what AI calls it."""
    answer = {"position": 1, "brands": brands, "cited": False, "sources": [], "domains": domains or {}}
    return {
        "brand": "The 3D Printing Store India",
        "domain": "the3dprintingstore.in",
        "engines": ["ChatGPT"],
        "prompts": [{"prompt": "p", "intent": "best", "answers": {"ChatGPT": answer}}],
    }


def test_the_brand_called_by_its_site_name_is_not_its_own_competitor():
    prompts = _one_answer(["The 3D Printing Store", "PrintMe3D"])
    keys = [c["key"] for c in overview.competitors(prompts, overview.answers(prompts))]
    assert keys == ["printme3d"]


def test_a_rival_on_the_brands_own_site_is_dropped():
    prompts = _one_answer(["3DP Store", "PrintMe3D"], {"3DP Store": "shop.the3dprintingstore.in"})
    rows = overview.answers(prompts)
    assert [c["key"] for c in overview.competitors(prompts, rows)] == ["printme3d"]
    board = overview.leaderboard(prompts, rows, overview.competitors(prompts, rows), None)
    assert [p["is_you"] for p in board].count(True) == 1 and len(board) == 2


def test_engine_without_a_mention_has_no_rank():
    rows = overview.answers(PROMPTS)
    engines = {e["engine"]: e for e in overview.by_engine(PROMPTS, rows, overview.competitors(PROMPTS, rows))}
    assert engines["Claude"]["visibility"] == 0
    assert engines["Claude"]["rank"] is None  # not "#1" because nobody beat 0%
    assert engines["ChatGPT"]["rank"] is not None


def test_owner_competitors_replace_the_ones_ai_named():
    given = {**PROMPTS, "rivals_given": [{"name": "Profound", "domain": "tryprofound.com"}]}
    rows = overview.answers(given)
    rivals = overview.competitors(given, rows)
    assert [r["name"] for r in rivals] == ["Profound"]
    board = overview.leaderboard(given, rows, rivals, None)
    assert [p["name"] for p in board if not p["is_you"]] == ["Profound"]


def test_owner_competitors_never_include_the_brand():
    given = {**PROMPTS, "rivals_given": [{"name": "Signalor", "domain": "signalor.ai"}]}
    rows = overview.answers(given)
    assert overview.competitors(given, rows) != []  # falls back to the brands AI named
