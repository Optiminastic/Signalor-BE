"""Signals install via the GitHub Agent (epic Feature 5): the tracker in the root
layout and the AI-crawler middleware, written deterministically, never secrets."""

from django.test import SimpleTestCase, TestCase, override_settings

from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from apps.remediation.services import fixers
from apps.signals import install
from apps.signals.models import TrackerSite

API = "https://api.signalor.ai"
LAYOUT = """export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        {children}
      </body>
    </html>
  )
}
"""


class InstallPiecesTests(SimpleTestCase):
    def test_the_tag_goes_before_body_close_once(self):
        tag = install.script_tag(API, "KEY123")
        new = install.inject_tracker_into_layout(LAYOUT, tag)
        self.assertIn(f"{tag}\n      </body>", new)
        self.assertIsNone(install.inject_tracker_into_layout(new, tag))  # idempotent

    def test_a_layout_without_body_is_left_alone(self):
        self.assertIsNone(install.inject_tracker_into_layout("export default function L() {}", "<x />"))

    def test_next_16_gets_proxy_older_gets_middleware(self):
        self.assertEqual(install.crawler_middleware(API, "^16.0.1", False).path, "proxy.ts")
        old = install.crawler_middleware(API, "15.3.0", True)
        self.assertEqual(old.path, "src/middleware.ts")
        self.assertIn("export function middleware(", old.source)

    def test_the_middleware_reads_the_token_from_env_never_inline(self):
        source = install.crawler_middleware(API, "15", False).source
        self.assertIn("process.env.SIGNALOR_SERVER_TOKEN", source)
        self.assertIn(f"{API}/api/signals/server/collect/", source)
        self.assertIn("next-router-prefetch", source)
        self.assertIn("event.waitUntil", source)
        self.assertIn("gptbot", source)
        self.assertNotIn('token: "', source)


class FakeClient:
    def __init__(self, files):
        self._files = files

    def get_file(self, path, ref=None):
        return self._files.get(path)


@override_settings(SIGNALS_PUBLIC_API_URL=API)
class FixerTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Brand", owner_email="o@brand.co.uk", url="https://brand.co.uk"
        )
        self.run = AnalysisRun.objects.create(
            url="https://brand.co.uk", organization=self.org, email="o@brand.co.uk"
        )
        self.profile = {"default_branch": "main", "layout_path": "app/layout.tsx", "next_version": "^16.0.1"}

    def build(self, files):
        return fixers.build_edits(FakeClient(files), self.profile, self.run, [fixers.SIGNALS_TRACKING])

    def test_one_pr_with_the_tracker_and_middleware_and_a_token_note(self):
        result = self.build({"app/layout.tsx": {"text": LAYOUT, "sha": "abc"}})
        self.assertEqual(result.applied, [fixers.SIGNALS_TRACKING])
        paths = {e.path: e for e in result.edits}
        self.assertEqual(set(paths), {"app/layout.tsx", "proxy.ts"})
        key = TrackerSite.objects.get(organization=self.org).key
        self.assertIn(f'data-site="{key}"', paths["app/layout.tsx"].new_content)
        self.assertEqual(paths["app/layout.tsx"].sha, "abc")
        self.assertTrue(any("SIGNALOR_SERVER_TOKEN" in n for n in result.notes))

    def test_an_existing_middleware_is_never_overwritten(self):
        result = self.build(
            {"app/layout.tsx": {"text": LAYOUT, "sha": "abc"}, "middleware.ts": {"text": "x", "sha": "m"}}
        )
        self.assertEqual([e.path for e in result.edits], ["app/layout.tsx"])
        self.assertTrue(any("already has `middleware.ts`" in n for n in result.notes))

    def test_already_installed_everywhere_means_skipped(self):
        installed = install.inject_tracker_into_layout(LAYOUT, install.script_tag(API, "K"))
        result = self.build(
            {"app/layout.tsx": {"text": installed, "sha": "a"}, "proxy.ts": {"text": "y", "sha": "p"}}
        )
        self.assertEqual((result.edits, result.skipped), ([], [fixers.SIGNALS_TRACKING]))

    @override_settings(SIGNALS_PUBLIC_API_URL="")
    def test_without_the_api_address_nothing_is_installed(self):
        result = self.build({"app/layout.tsx": {"text": LAYOUT, "sha": "abc"}})
        self.assertEqual((result.edits, result.skipped), ([], [fixers.SIGNALS_TRACKING]))
        self.assertTrue(result.notes)


class MiddlewareMatcherTests(SimpleTestCase):
    def test_the_matcher_skips_assets_but_keeps_pages_and_robots(self):
        """Evaluated with JavaScript's own string rules (via Node), as Next.js will read it."""
        import json
        import re
        import shutil
        import subprocess
        from unittest import SkipTest

        node = shutil.which("node")
        if not node:
            raise SkipTest("node is not installed")
        source = install.crawler_middleware(API, "15", False).source
        # The matcher's TypeScript string literal, quotes included, exactly as written.
        line = next(ln for ln in source.splitlines() if ln.strip().startswith("matcher:"))
        literal = line[line.index('"') : line.rindex('"') + 1]
        paths = [
            "/products/trail-shoe",
            "/robots.txt",
            "/images/hero.webp",
            "/_next/static/c.js",
            "/shop/apng",
        ]
        script = f"const re = new RegExp('^' + {literal} + '$'); console.log(JSON.stringify({json.dumps(paths)}.map(p => re.test(p))))"
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)  # noqa: S603
        self.assertEqual(json.loads(out.stdout), [True, True, False, False, True], out.stderr)


class GithubStatusFrameworkTests(TestCase):
    def test_the_status_says_which_framework_the_repo_uses(self):
        from apps.github_agent.models import GithubInstallation

        org = Organization.objects.create(name="Brand", owner_email="o@b.co", url="https://b.co")
        run = AnalysisRun.objects.create(url="https://b.co", organization=org, email="o@b.co")
        resp = self.client.get(f"/api/github/runs/s/{run.slug}/status/")
        self.assertEqual(resp.json()["framework"], "")
        GithubInstallation.objects.create(
            organization=org, installation_id=5, repo_full_name="b/site", repo_profile={"framework": "nextjs"}
        )
        self.assertEqual(
            self.client.get(f"/api/github/runs/s/{run.slug}/status/").json()["framework"], "nextjs"
        )
