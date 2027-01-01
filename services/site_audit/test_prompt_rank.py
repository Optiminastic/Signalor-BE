"""Tests for the user's own prompts in prompt_rank.py. Run: python -m pytest test_prompt_rank.py -q"""

from unittest import mock

import prompt_rank

SITE = {"url": "https://the3dprintingstore.in", "title": "3D printing store"}


def test_clean_prompts_trims_dedupes_and_caps():
    raw = ["  Best store ", "best store", "", 5, "x" * 400] + [
        f"q{i}" for i in range(prompt_rank.MAX_PROMPTS + 8)
    ]
    out = prompt_rank.clean_prompts(raw)
    assert out[0] == "Best store" and len(out[1]) == prompt_rank.PROMPT_MAX_CHARS
    assert len(out) == prompt_rank.MAX_PROMPTS
    assert prompt_rank.clean_prompts("not a list") == []


def test_given_prompts_are_asked_word_for_word_with_the_models_fanout():
    model_json = (
        '{"brand": "The 3D Printing Store", "category": "3D printing", "market": "India", "prompts": ['
        '{"prompt": "a reworded question", "intent": "best", "fanout": ["best 3d store india"]}]}'
    )
    with (
        mock.patch.object(prompt_rank, "_openrouter", return_value=({}, 0.0)),
        mock.patch.object(prompt_rank, "_text_and_citations", return_value=(model_json, [])),
    ):
        plan = prompt_rank.write_prompts(
            SITE, 6, prompt_rank.Ledger(), ["Where to buy PLA?", "Best printer?"]
        )
    assert [p["prompt"] for p in plan["prompts"]] == ["Where to buy PLA?", "Best printer?"]
    assert plan["prompts"][0]["fanout"] == ["best 3d store india"]
    assert plan["prompts"][1]["fanout"] == []  # the model wrote fewer; the question is kept anyway
    assert plan["market"] == "India"


def test_market_line_names_the_chosen_market():
    import prompt_rank

    assert "United States" in prompt_rank._market_line("United States")
    assert prompt_rank._market_line("") == ""


def test_clean_rivals_keeps_named_rows_only():
    import prompt_rank

    rows = prompt_rank.clean_rivals([{"name": " Rival ", "domain": "Rival.com"}, {"domain": "x.com"}, "bad"])
    assert rows == [{"name": "Rival", "domain": "rival.com"}]
