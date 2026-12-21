import unittest
from unittest import mock

import engines
import requests


class FinalUrlTests(unittest.TestCase):
    def test_follows_redirects_to_the_landing_url(self):
        resp = mock.Mock(url="https://www.x.com/")
        with mock.patch.object(engines.requests, "get", return_value=resp) as get:
            self.assertEqual(engines.final_url("https://x.com"), "https://www.x.com/")
        self.assertTrue(get.call_args.kwargs["allow_redirects"])

    def test_keeps_the_url_when_the_site_cannot_be_reached(self):
        with mock.patch.object(engines.requests, "get", side_effect=requests.ConnectionError):
            self.assertEqual(engines.final_url("https://x.com"), "https://x.com")


if __name__ == "__main__":
    unittest.main()
