"""Tests for renderer.py's checks. Run: python -m pytest test_renderer.py -q (needs playwright)."""

from unittest import mock

import pytest
import renderer


def test_bot_checks_are_recognised():
    assert renderer.is_challenge("Just a moment...", "<html></html>")
    assert renderer.is_challenge("Home", '<div id="px-captcha"></div>')
    assert not renderer.is_challenge("Home", "<html><body>Welcome</body></html>")


def test_images_fonts_trackers_and_private_hosts_are_skipped():
    assert renderer._skip("https://site.example/a.png", "image")
    assert renderer._skip("https://www.googletagmanager.com/gtm.js", "script")
    assert renderer._skip("http://127.0.0.1/admin", "document")
    assert renderer._skip("http://169.254.169.254/latest", "xhr")
    assert not renderer._skip("https://site.example/app.js", "script")


def test_only_public_pages_open():
    with mock.patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.5", 0))]):
        with pytest.raises(renderer.RenderError):
            renderer.check_public("https://intranet.example/")
    with mock.patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))]):
        renderer.check_public("https://site.example/")
    with pytest.raises(renderer.RenderError):
        renderer.check_public("file:///etc/passwd")
