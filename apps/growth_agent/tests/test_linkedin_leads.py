"""
LinkedIn leads for outreach: when a site shows no email, the card offers the person's LinkedIn.

Run: python manage.py test apps.growth_agent.tests.test_linkedin_leads --settings=config.settings.test
"""

from unittest import mock

from django.test import SimpleTestCase

from ..services.outreach import channel
from ..services.outreach.contact_finders import apollo
from ..services.outreach.contact_finders.base import Candidate, linkedin_or_empty
from ..services.outreach.contact_finders.registry import FindResult

FINDERS = "apps.growth_agent.services.outreach.channel.finders"


class LinkedinUrlTests(SimpleTestCase):
    def test_only_real_linkedin_profiles_are_kept(self):
        self.assertEqual(linkedin_or_empty("linkedin.com/in/ana"), "https://linkedin.com/in/ana")
        self.assertEqual(
            linkedin_or_empty("https://www.linkedin.com/in/ana"), "https://www.linkedin.com/in/ana"
        )
        for bad in ("http://linkedin.com/in/ana", "https://linkedin.com.evil.io/in/x", "", None, 42):
            self.assertEqual(linkedin_or_empty(bad), "", bad)

    def test_apollo_people_carry_their_profile(self):
        payload = {
            "people": [
                {"id": "p1", "first_name": "Ana", "title": "Editor", "linkedin_url": "http://x.io"},
                {
                    "id": "p2",
                    "first_name": "Bo",
                    "title": "Writer",
                    "linkedin_url": "https://www.linkedin.com/in/bo",
                },
            ]
        }
        found = apollo.candidates_from(payload)
        self.assertEqual([c.linkedin_url for c in found], ["", "https://www.linkedin.com/in/bo"])


class LinkedinLeadTests(SimpleTestCase):
    def person(self, linkedin):
        return Candidate("apollo", "p", "Bo Writer", "Senior editor", "", "", linkedin)

    def test_the_first_person_with_a_profile_is_the_lead(self):
        result = FindResult(candidates=[self.person(""), self.person("https://www.linkedin.com/in/bo")])
        with mock.patch(FINDERS) as finders:
            finders.configured.return_value = ["apollo"]
            finders.find_all.return_value = result
            lead = channel.linkedin_lead(object(), "techradar.com")
        self.assertEqual(
            lead,
            {
                "linkedin_url": "https://www.linkedin.com/in/bo",
                "contact_name": "Bo Writer",
                "contact_title": "Senior editor",
            },
        )

    def test_no_finder_or_a_failing_one_gives_no_lead(self):
        with mock.patch(FINDERS) as finders:
            finders.configured.return_value = []
            self.assertEqual(channel.linkedin_lead(object(), "techradar.com"), {})
            finders.find_all.assert_not_called()
            finders.configured.return_value = ["apollo"]
            finders.find_all.side_effect = RuntimeError("apollo down")
            self.assertEqual(channel.linkedin_lead(object(), "techradar.com"), {})
