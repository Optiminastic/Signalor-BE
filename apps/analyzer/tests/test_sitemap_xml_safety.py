"""The sitemap parser must refuse an entity bomb.

Sitemaps are fetched from whatever domain a user submits for analysis, so the
XML is attacker-controlled. ``xml.etree.ElementTree`` expands internal entities,
which turns a few hundred bytes into gigabytes and OOMs the shared analysis
worker. ``core.xml_safe`` removes the mechanism by refusing any DTD; this pins
that the pipeline actually goes through it.
"""

import gzip
from unittest import mock

from django.test import SimpleTestCase

from apps.analyzer.pipeline import sitemap_audit
from apps.analyzer.pipeline.sitemap_audit import _page_sitemaps_first, _parse_sitemap_xml, _sitemap_bytes

BOMB = (
    b'<!DOCTYPE r [<!ENTITY a "AAAAAAAAAA">'
    b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><r>&c;</r>'
)

SITEMAP = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    b"<url><loc>https://example.com/a</loc></url>"
    b"<url><loc>https://example.com/b</loc></url>"
    b"</urlset>"
)


class SitemapXmlSafetyTests(SimpleTestCase):
    def test_an_entity_bomb_yields_nothing_instead_of_expanding(self):
        self.assertEqual(_parse_sitemap_xml(BOMB), ([], []))

    def test_a_real_sitemap_is_unaffected(self):
        _children, urls = _parse_sitemap_xml(SITEMAP)

        self.assertEqual(urls, ["https://example.com/a", "https://example.com/b"])


class CompressedSitemapTests(SimpleTestCase):
    def test_a_gzipped_sitemap_is_unpacked_and_read(self):
        _children, urls = _parse_sitemap_xml(_sitemap_bytes(gzip.compress(SITEMAP)))
        self.assertEqual(urls, ["https://example.com/a", "https://example.com/b"])

    def test_plain_xml_passes_through_and_junk_gzip_yields_nothing(self):
        self.assertEqual(_sitemap_bytes(SITEMAP), SITEMAP)
        self.assertEqual(_sitemap_bytes(b"\x1f\x8bnot really gzip"), b"")

    def test_unpacking_stops_at_the_size_cap(self):
        packed = gzip.compress(b"A" * 5000)
        with mock.patch.object(sitemap_audit, "MAX_SITEMAP_BYTES", 100):
            self.assertEqual(len(_sitemap_bytes(packed)), 100)


class SitemapOrderTests(SimpleTestCase):
    def test_site_page_sitemaps_are_read_before_user_content(self):
        robots = [
            "https://www.fiverr.example/sitemap_gigs.xml.gz",
            "https://www.fiverr.example/sitemap_users.xml.gz",
            "https://www.fiverr.example/sitemap_categories.xml.gz",
            "https://www.fiverr.example/sitemap_static_pages.xml.gz",
        ]
        self.assertEqual(
            _page_sitemaps_first(robots)[:2],
            [robots[3], robots[2]],
        )
