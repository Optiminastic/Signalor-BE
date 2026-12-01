"""The developer API explorer: off by default, and a route list that matches the URL config."""

from django.test import SimpleTestCase, override_settings

from core.devtools.routes import _clean, api_routes


class ExplorerAccessTests(SimpleTestCase):
    @override_settings(API_EXPLORER_ENABLED=False)
    def test_off_means_404_for_page_and_route_list(self):
        self.assertEqual(self.client.get("/api/_explorer/").status_code, 404)
        self.assertEqual(self.client.get("/api/_explorer/routes/").status_code, 404)

    @override_settings(API_EXPLORER_ENABLED=True)
    def test_on_serves_the_page_and_the_routes(self):
        page = self.client.get("/api/_explorer/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "API Explorer")
        routes = self.client.get("/api/_explorer/routes/").json()["routes"]
        self.assertTrue(any(r["path"] == "/api/health/" for r in routes))

    @override_settings(API_EXPLORER_ENABLED=True)
    def test_route_list_is_read_only(self):
        self.assertEqual(self.client.post("/api/_explorer/routes/").status_code, 405)

    def test_production_settings_never_enable_it(self):
        """Read as source: importing production settings needs real secrets."""
        from pathlib import Path

        from django.conf import settings

        source = (Path(settings.BASE_DIR) / "config" / "settings" / "production.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("API_EXPLORER_ENABLED = False", source)


class RouteCatalogueTests(SimpleTestCase):
    def setUp(self):
        self.routes = {r["path"]: r for r in api_routes()}

    def test_only_api_routes_and_never_the_explorer_itself(self):
        self.assertTrue(self.routes)
        self.assertTrue(all(p.startswith("/api/") for p in self.routes))
        self.assertFalse(any(p.startswith("/api/_explorer/") for p in self.routes))

    def test_methods_path_params_and_hints_for_a_known_view(self):
        domains = next(
            r for p, r in self.routes.items() if p.startswith("/api/analyzer/runs/s/<slug>/prompts/")
        )
        self.assertIn("slug", domains["path_params"])
        methods = {m["method"] for m in domains["methods"]}
        self.assertIn("GET", methods)
        self.assertNotIn("OPTIONS", methods)
        self.assertEqual(domains["group"], "analyzer")

    def test_regex_patterns_are_readable(self):
        self.assertEqual(_clean(r"^runs/(?P<slug>[\w-]+)/report\.pdf$"), "runs/<slug>/report.pdf")
        self.assertEqual(
            _clean("runs/s/<str:slug>/prompts/<int:track_id>/"), "runs/s/<slug>/prompts/<track_id>/"
        )

    def test_docs_are_the_views_own_never_the_framework_base(self):
        base_doc = "Intentionally simple parent class"
        self.assertFalse(any(base_doc in r["doc"] for r in self.routes.values()))
