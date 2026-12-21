"""Tests for which earlier run the changes columns compare with. Run: python -m pytest test_previous.py -q"""

import json
import os
import tempfile
from pathlib import Path

os.environ["SITE_AUDIT_RUNS_DIR"] = tempfile.mkdtemp()

import app  # noqa: E402 (needs the runs folder set first)


def _save(job_id: str, domain: str) -> None:
    folder = Path(os.environ["SITE_AUDIT_RUNS_DIR"]) / job_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "prompts.json").write_text(json.dumps({"status": "done", "domain": domain}), encoding="utf-8")


def test_previous_job_id_accepts_only_job_ids():
    assert app.previous_job_id("0123456789") == "0123456789"
    for bad in ("", None, 12, "../../etc", "0123456789a", "ABCDEF0123"):
        assert app.previous_job_id(bad) == ""


def test_compares_only_with_the_named_job():
    _save("aaaaaaaaaa", "signalor.ai")  # another account's run of the same site
    _save("bbbbbbbbbb", "signalor.ai")
    first = {
        "id": "cccccccccc",
        "options": {"previous_job": ""},
        "prompts": {"result": {"domain": "signalor.ai"}},
    }
    assert app.previous_prompts(first) is None
    later = {"id": "dddddddddd", "options": {"previous_job": "bbbbbbbbbb"}}
    assert app.previous_prompts(later)["domain"] == "signalor.ai"
