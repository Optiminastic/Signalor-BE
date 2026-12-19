"""Deleting a brand needs an emailed one-time code, checked on the server.

Run: manage.py test apps.organizations.tests.test_org_delete_code
         --settings=config.settings.test
"""

import re

from django.core import mail

from apps.accounts.models import DeletionCode
from apps.organizations.models import Organization

from .test_org_detail_authz import OWNER, STRANGER, AuthzTestCase, as_verified


def emailed_code() -> str:
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


class OrgDeleteCodeTests(AuthzTestCase):
    def code_url(self, org=None) -> str:
        return self.url(org) + "delete-code/"

    def request_code(self, org=None, **headers):
        return self.client.post(self.code_url(org), **headers)

    def exists(self, org) -> bool:
        return Organization.objects.filter(pk=org.pk).exists()

    def test_the_owner_is_emailed_a_code_naming_the_brand(self):
        with as_verified(OWNER):
            response = self.request_code()
        self.assertEqual(response.status_code, 202)
        self.assertEqual([m.to for m in mail.outbox], [[OWNER]])
        self.assertIn("Acme", mail.outbox[0].body)

    def test_a_stranger_gets_the_not_found_answer_and_no_email(self):
        with as_verified(STRANGER):
            response = self.request_code()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(DeletionCode.objects.count(), 0)

    def test_an_anonymous_caller_gets_401_and_no_email(self):
        self.assertEqual(self.request_code().status_code, 401)
        self.assertEqual(mail.outbox, [])

    def test_an_agency_admin_cannot_request_a_delete_code(self):
        with as_verified("admin@example.test"):
            response = self.request_code(self.agency_org)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(mail.outbox, [])

    def test_delete_without_a_code_is_refused_and_the_brand_survives(self):
        with as_verified(OWNER):
            response = self.delete()
        self.assertEqual((response.status_code, response.json()["code"]), (400, "delete_code_required"))
        self.assertTrue(self.exists(self.org))

    def test_delete_with_a_wrong_code_is_refused_and_the_brand_survives(self):
        with as_verified(OWNER):
            self.request_code()
            wrong = "000000" if emailed_code() != "000000" else "111111"
            response = self.delete(code=wrong)
        self.assertEqual((response.status_code, response.json()["code"]), (400, "delete_code_invalid"))
        self.assertTrue(self.exists(self.org))

    def test_delete_with_the_emailed_code_removes_the_brand_and_only_that_one(self):
        with as_verified(OWNER):
            self.request_code()
            response = self.delete(code=emailed_code())
        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.exists(self.org))
        self.assertTrue(self.exists(self.other_org))

    def test_a_code_cannot_be_used_twice(self):
        with as_verified(OWNER):
            self.request_code()
            code = emailed_code()
            self.assertEqual(self.delete(code=code).status_code, 204)
            second = Organization.objects.create(name="Second", url="https://second.test", owner_email=OWNER)
            self.assertEqual(self.delete(org=second, code=code).status_code, 400)
        self.assertTrue(self.exists(second))

    def test_a_code_for_one_brand_does_not_delete_another(self):
        second = Organization.objects.create(name="Second", url="https://second.test", owner_email=OWNER)
        with as_verified(OWNER):
            self.request_code()
            response = self.delete(org=second, code=emailed_code())
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.exists(second))
        self.assertTrue(self.exists(self.org))

    def test_a_code_sent_in_a_query_string_is_not_accepted(self):
        with as_verified(OWNER):
            self.request_code()
            response = self.client.delete(self.url() + f"?code={emailed_code()}")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.exists(self.org))
