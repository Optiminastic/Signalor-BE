"""engines.live: counts only when an engine really counts something."""

import engines


def test_live_reports_real_counts_only(tmp_path):
    reports = tmp_path / "unlighthouse" / "reports"
    for page in ("home", "about"):
        (reports / page).mkdir(parents=True)
        (reports / page / "lighthouse.html").write_text("x", encoding="utf-8")
    job = {
        "engines": ["codoseo", "librecrawl", "lighthouse", "prompts"],
        "options": {"max_pages": 100},
        "codoseo": {"status": "done"},
        "librecrawl": {"status": "running", "started_at": 1, "progress": {"urls": 38}},
        "lighthouse": {"status": "running", "started_at": 1},
        "prompts": {"status": "running", "started_at": 1, "progress": {"done": None, "total": None}},
    }
    live = engines.live(job, tmp_path)
    assert live["codoseo"] == {"fraction": 1.0}
    assert live["librecrawl"] == {"fraction": 0.38, "done": 38}
    assert live["lighthouse"]["done"] == 2
    assert "done" not in live["prompts"]
