"""LibreCrawl's per-crawl settings. Run: python -m pytest test_librecrawl_settings.py -q"""

import engines


def test_caps_the_crawl_and_sets_the_polite_delay():
    out = engines.librecrawl_settings({"maxUrls": 5_000_000}, max_pages=200)
    assert out["maxUrls"] == 200
    assert out["crawlDelay"] == engines.LIBRECRAWL_DELAY_SEC


def test_asks_for_images_the_way_a_browser_does():
    # A server that answers 406 to a bare "*/*" request is not broken; it wants an image Accept.
    out = engines.librecrawl_settings({}, max_pages=10)
    assert "Accept: image/avif,image/webp" in out["customHeaders"]
    assert "*/*;q=0.8" in out["customHeaders"]


def test_pages_stay_acceptable_with_the_image_header():
    # HTML must still match: the header ends in a wildcard.
    accept = engines.IMAGE_ACCEPT
    assert accept.endswith("*/*;q=0.8")


def test_keeps_headers_already_configured():
    out = engines.librecrawl_settings({"customHeaders": "X-Team: signalor"}, max_pages=10)
    lines = out["customHeaders"].splitlines()
    assert "X-Team: signalor" in lines
    assert any(line.startswith("Accept:") for line in lines)


def test_does_not_duplicate_the_accept_header_on_repeat_runs():
    once = engines.librecrawl_settings({}, max_pages=10)
    twice = engines.librecrawl_settings(once, max_pages=10)
    assert twice["customHeaders"].count("Accept:") == 1


def test_a_header_the_team_set_for_accept_is_left_alone():
    out = engines.librecrawl_settings({"customHeaders": "accept: text/html"}, max_pages=10)
    assert out["customHeaders"].lower().count("accept:") == 1
    assert "text/html" in out["customHeaders"]


def test_does_not_change_the_settings_it_was_given():
    original = {"maxUrls": 1, "customHeaders": ""}
    engines.librecrawl_settings(original, max_pages=10)
    assert original == {"maxUrls": 1, "customHeaders": ""}
