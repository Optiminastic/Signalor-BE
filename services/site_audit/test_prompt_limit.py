"""The most prompts one analysis asks. Run: python -m pytest test_prompt_limit.py -q"""

import prompt_rank

import app

LARGEST_PLAN_PROMPTS = 50


def test_one_run_can_ask_every_prompt_of_the_largest_plan():
    assert prompt_rank.MAX_PROMPTS >= LARGEST_PLAN_PROMPTS


def test_the_service_and_the_prompt_engine_agree_on_the_limit():
    assert app.MAX_PROMPTS == prompt_rank.MAX_PROMPTS


def test_the_users_own_prompts_are_kept_up_to_that_limit():
    own = [f"Question number {n}?" for n in range(60)]
    assert len(prompt_rank.clean_prompts(own)) == prompt_rank.MAX_PROMPTS


def test_the_page_limit_covers_the_largest_plan():
    assert app.MAX_PAGES_LIMIT >= 1000
