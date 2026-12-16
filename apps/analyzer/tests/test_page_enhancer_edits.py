"""Page Enhancer: saved suggestions, applying them to the live page, checks and undo.

Run: python manage.py test apps.analyzer.tests.test_page_enhancer_edits --settings=config.settings.test
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PageEdit, PageEnhancement
from apps.analyzer.services import content_optimisation as co
from apps.analyzer.services import page_edits, page_enhancements
from apps.integrations.models import Integration
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
URL = "https://bandra.example/about"
OLD, NEW = "We make tables.", "Hand-built oak tables from our Bandra workshop."
S = PageEdit.Status
LIVE = "apps.analyzer.services.page_edits.page_text"
WRITE = "apps.analyzer.services.content_optimisation.apply_element_edit"


def page(*texts: str) -> str:
    return page_edits._norm(" ".join(texts))


class Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra Oak", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        Integration.objects.create(
            organization=self.org,
            provider="wordpress",
            is_active=True,
            metadata={"site_url": "https://bandra.example", "signalor_api_key": "k"},
        )
        self.enh = PageEnhancement.objects.create(
            organization=self.org,
            analysis_run=self.run,
            url=URL,
            status="ready",
            check_passed=True,
            suggestions=[
                {"id": 0, "tag": "p", "current": OLD, "proposed": NEW, "reason": "Names the workshop."}
            ],
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/enhancer/"

    def apply_via_api(self, email=OWNER, **body):
        with mock.patch("apps.analyzer.services.page_edits.start") as start:
            res = self.client.post(
                f"{self.base}{self.enh.id}/edits/", {"email": email, **body}, format="json"
            )
        return res, start


class EnhanceRequestTests(Base):
    def test_starts_in_background_and_reuses_a_running_one(self):
        with mock.patch("apps.analyzer.services.page_enhancements.start") as start:
            first = self.client.post(
                self.base, {"email": OWNER, "url": "https://bandra.example/shop"}, format="json"
            )
            again = self.client.post(
                self.base, {"email": OWNER, "url": "https://bandra.example/shop"}, format="json"
            )
        self.assertEqual((first.status_code, again.status_code), (202, 200))
        self.assertEqual(first.json()["id"], again.json()["id"])
        start.assert_called_once()

    def test_other_sites_are_refused(self):
        res = self.client.post(self.base, {"email": OWNER, "url": "https://rival.example/"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_generate_stores_the_suggestions(self):
        enh = PageEnhancement.objects.create(organization=self.org, analysis_run=self.run, url=URL)
        result = {"title": "About", "suggestions": [{"id": 0}], "check_passed": True, "check_issues": []}
        with mock.patch.object(page_enhancements.page_enhancer, "enhance_page", return_value=result):
            page_enhancements.generate(enh.id)
        enh.refresh_from_db()
        self.assertEqual((enh.status, enh.title, len(enh.suggestions)), ("ready", "About", 1))

    def test_generate_keeps_the_reason_it_failed(self):
        enh = PageEnhancement.objects.create(organization=self.org, analysis_run=self.run, url=URL)
        err = page_enhancements.PageEnhancerError("Couldn't open that page.")
        with mock.patch.object(page_enhancements.page_enhancer, "enhance_page", side_effect=err):
            page_enhancements.generate(enh.id)
        enh.refresh_from_db()
        self.assertEqual((enh.status, enh.error), ("failed", "Couldn't open that page."))


class AccessTests(Base):
    def test_another_account_sees_and_changes_nothing(self):
        edit = PageEdit.objects.create(
            organization=self.org,
            enhancement=self.enh,
            suggestion_id=0,
            url=URL,
            original_text=OLD,
            new_text=NEW,
            status=S.APPLIED,
        )
        self.assertEqual(self.client.get(self.base, {"email": STRANGER}).status_code, 404)
        self.assertEqual(self.client.get(f"{self.base}{self.enh.id}/", {"email": STRANGER}).status_code, 404)
        res, start = self.apply_via_api(email=STRANGER, suggestion_id=0)
        self.assertEqual(res.status_code, 404)
        start.assert_not_called()
        for action in ("undo", "check"):
            r = self.client.post(f"{self.base}edits/{edit.id}/{action}/", {"email": STRANGER}, format="json")
            self.assertEqual(r.status_code, 404)

    def test_owner_reads_the_run_with_its_edits(self):
        PageEdit.objects.create(
            organization=self.org,
            enhancement=self.enh,
            suggestion_id=0,
            url=URL,
            original_text=OLD,
            new_text=NEW,
            status=S.APPLIED,
        )
        data = self.client.get(f"{self.base}{self.enh.id}/", {"email": OWNER}).json()
        self.assertEqual((len(data["suggestions"]), len(data["edits"]), data["applied_count"]), (1, 1, 1))


class ApplyRequestTests(Base):
    def test_suggested_text_is_queued_once(self):
        res, start = self.apply_via_api(suggestion_id=0)
        again, start2 = self.apply_via_api(suggestion_id=0)
        self.assertEqual((res.status_code, again.status_code), (202, 200))
        edit = PageEdit.objects.get()
        self.assertEqual((edit.new_text, edit.original_text, edit.status), (NEW, OLD, "queued"))
        start.assert_called_once_with(edit.id, "apply")
        start2.assert_not_called()

    def test_edited_text_is_what_gets_applied(self):
        res, _ = self.apply_via_api(suggestion_id=0, text="  Oak tables,  built in Bandra. ")
        self.assertEqual(res.json()["new_text"], "Oak tables, built in Bandra.")

    def test_flagged_suggestion_needs_an_edit_first(self):
        PageEnhancement.objects.filter(pk=self.enh.pk).update(check_passed=False)
        res, start = self.apply_via_api(suggestion_id=0)
        self.assertEqual(res.status_code, 409)
        start.assert_not_called()
        res, _ = self.apply_via_api(suggestion_id=0, text="Oak tables built in Bandra.")
        self.assertEqual(res.status_code, 202)

    def test_needs_a_store_connection(self):
        Integration.objects.all().delete()
        res, _ = self.apply_via_api(suggestion_id=0)
        self.assertEqual(res.status_code, 409)
        self.assertIn("WordPress or Shopify", res.json()["detail"])

    def test_already_applied_must_be_undone_first(self):
        PageEdit.objects.create(
            organization=self.org,
            enhancement=self.enh,
            suggestion_id=0,
            url=URL,
            original_text=OLD,
            new_text=NEW,
            status=S.APPLIED,
        )
        res, _ = self.apply_via_api(suggestion_id=0)
        self.assertEqual(res.status_code, 409)

    def test_unknown_suggestion(self):
        res, _ = self.apply_via_api(suggestion_id=9)
        self.assertEqual(res.status_code, 404)


class ApplyTests(Base):
    def make(self, status=S.QUEUED) -> PageEdit:
        return PageEdit.objects.create(
            organization=self.org,
            enhancement=self.enh,
            suggestion_id=0,
            url=URL,
            original_text=OLD,
            new_text=NEW,
            status=status,
        )

    def run_apply(self, edit, pages, write=None, write_error=None):
        result = write or {"saved": ["body_html"], "failed": []}
        with (
            mock.patch(LIVE, side_effect=pages),
            mock.patch(WRITE, return_value=result, side_effect=write_error) as w,
        ):
            page_edits.apply(edit.id)
        edit.refresh_from_db()
        return w

    def test_applied_and_seen_on_the_page(self):
        edit = self.make()
        w = self.run_apply(edit, [page("Intro", OLD), page("Intro", NEW)])
        w.assert_called_once_with(self.run, URL, OLD, NEW)
        self.assertEqual((edit.status, edit.live_ok), ("applied", True))
        self.assertIsNotNone(edit.applied_at)

    def test_page_changed_since_the_suggestion_means_nothing_is_sent(self):
        edit = self.make()
        w = self.run_apply(edit, [page("Something else entirely")])
        w.assert_not_called()
        self.assertEqual(edit.status, "failed")
        self.assertIn("no longer shows", edit.error)

    def test_a_reported_timeout_that_actually_landed_counts_as_applied(self):
        edit = self.make()
        refused = {"saved": [], "failed": [{"field": "body_html", "message": "WordPress plugin timed out."}]}
        self.run_apply(edit, [page(OLD), page(NEW)], write=refused)
        self.assertEqual((edit.status, edit.live_ok), ("applied", True))

    def test_a_refusal_is_stored(self):
        edit = self.make()
        refused = {"saved": [], "failed": [{"field": "body_html", "message": "Plugin is inactive."}]}
        self.run_apply(edit, [page(OLD), page(OLD)], write=refused)
        self.assertEqual((edit.status, edit.error), ("failed", "Plugin is inactive."))

    def test_unclear_write_needs_a_check(self):
        edit = self.make()
        self.run_apply(edit, [page(OLD), page(OLD)], write_error=RuntimeError("socket closed"))
        self.assertEqual(edit.status, "unknown")

    def test_saved_but_cached_page_still_counts(self):
        edit = self.make()
        self.run_apply(edit, [page(OLD), page(OLD)])
        self.assertEqual((edit.status, edit.live_ok), ("applied", False))

    def test_only_a_queued_edit_is_run(self):
        edit = self.make(status=S.APPLIED)
        w = self.run_apply(edit, [page(OLD)])
        w.assert_not_called()

    def test_content_error_is_a_refusal(self):
        edit = self.make()
        self.run_apply(
            edit, [page(OLD), page(OLD)], write_error=co.ContentOptimisationError("Text not found.")
        )
        self.assertEqual((edit.status, edit.error), ("failed", "Text not found."))


class UndoAndCheckTests(Base):
    def make(self, status) -> PageEdit:
        return PageEdit.objects.create(
            organization=self.org,
            enhancement=self.enh,
            suggestion_id=0,
            url=URL,
            original_text=OLD,
            new_text=NEW,
            status=status,
        )

    def test_undo_puts_the_original_back(self):
        edit = self.make(S.APPLIED)
        with mock.patch("apps.analyzer.services.page_edits.start") as start:
            res = self.client.post(f"{self.base}edits/{edit.id}/undo/", {"email": OWNER}, format="json")
        self.assertEqual(res.status_code, 202)
        start.assert_called_once_with(edit.id, "undo")
        with mock.patch(LIVE, return_value=page(OLD)), mock.patch(WRITE, return_value={"saved": ["b"]}) as w:
            page_edits.undo(edit.id)
        w.assert_called_once_with(self.run, URL, NEW, OLD)
        edit.refresh_from_db()
        self.assertEqual(edit.status, "undone")

    def test_only_an_applied_edit_can_be_undone(self):
        edit = self.make(S.FAILED)
        res = self.client.post(f"{self.base}edits/{edit.id}/undo/", {"email": OWNER}, format="json")
        self.assertEqual(res.status_code, 409)

    def test_a_refused_undo_leaves_it_applied(self):
        edit = self.make(S.UNDOING)
        refused = {"saved": [], "failed": [{"field": "body_html", "message": "No."}]}
        with mock.patch(LIVE, return_value=page(NEW)), mock.patch(WRITE, return_value=refused):
            page_edits.undo(edit.id)
        edit.refresh_from_db()
        self.assertEqual((edit.status, edit.error), ("applied", "No."))

    def test_check_settles_an_unclear_edit(self):
        for shown, expected in ((NEW, "applied"), (OLD, "failed")):
            edit = self.make(S.UNKNOWN)
            with mock.patch(LIVE, return_value=page(shown)):
                res = self.client.post(f"{self.base}edits/{edit.id}/check/", {"email": OWNER}, format="json")
            self.assertEqual(res.json()["status"], expected)
            PageEdit.objects.filter(pk=edit.pk).update(status=S.UNDONE)
