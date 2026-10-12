import os
from unittest.mock import patch

from django.test import SimpleTestCase

from web.services.sponsor_slots import get_sponsor_ads


class SponsorSlotTests(SimpleTestCase):
    def test_disabled_with_missing_image_or_link(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_HOME_1_URL": "",
            "MAGICSCORE_SPONSOR_HOME_1_IMAGE": "",
            "MAGICSCORE_SPONSOR_HOME_2_URL": "",
            "MAGICSCORE_SPONSOR_HOME_2_IMAGE": "",
            "MAGICSCORE_SPONSOR_MATCH_1_URL": "",
            "MAGICSCORE_SPONSOR_MATCH_1_IMAGE": "",
        }):
            self.assertEqual(get_sponsor_ads("home"), [])
            self.assertEqual(get_sponsor_ads("match"), [])

    def test_sidebar_supports_one_tall_or_two_compact(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_HOME_1_URL": "https://example.com/a",
            "MAGICSCORE_SPONSOR_HOME_1_IMAGE": "https://example.com/a.png",
            "MAGICSCORE_SPONSOR_HOME_1_FORMAT": "tall",
            "MAGICSCORE_SPONSOR_HOME_2_URL": "https://example.com/b",
            "MAGICSCORE_SPONSOR_HOME_2_IMAGE": "https://example.com/b.png",
        }):
            ads = get_sponsor_ads("home")
            self.assertEqual([ad["format"] for ad in ads], ["tall", "compact"])
            self.assertEqual(len(ads), 2)

    def test_rejects_insecure_and_executable_urls(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_MATCH_1_URL": "javascript:alert(1)",
            "MAGICSCORE_SPONSOR_MATCH_1_IMAGE": "https://example.com/creative.webp",
        }):
            self.assertEqual(get_sponsor_ads("match"), [])
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_MATCH_1_URL": "https://user:pass@example.com/offer",
            "MAGICSCORE_SPONSOR_MATCH_1_IMAGE": "http://example.com/image.png",
        }):
            self.assertEqual(get_sponsor_ads("match"), [])

    def test_match_placement_is_single_and_wide(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_MATCH_1_URL": "https://example.com/offer",
            "MAGICSCORE_SPONSOR_MATCH_1_IMAGE": "https://example.com/creative.webp",
            "MAGICSCORE_SPONSOR_MATCH_1_NAME": "Example Partner",
        }):
            ads = get_sponsor_ads("match")
            self.assertEqual(len(ads), 1)
            self.assertEqual(ads[0]["format"], "wide")
            self.assertEqual(ads[0]["name"], "Example Partner")
