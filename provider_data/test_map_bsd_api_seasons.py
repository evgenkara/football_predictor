from datetime import date
from django.test import SimpleTestCase
from provider_data.management.commands.map_bsd_api_seasons import bsd_period, classify


class MapBsdApiSeasonTests(SimpleTestCase):
    def test_czech_2526(self):
        self.assertEqual(bsd_period("Chance Liga 25/26"), (2025, 2026))
        self.assertEqual(classify((2025,2026),[(2025,date(2025,7,18),date(2026,5,31))],"345"),("matched",2025))

    def test_calendar_year_kleague(self):
        self.assertEqual(bsd_period("K-League 1 2026"), (2026,2026))
        self.assertEqual(classify((2026,2026),[(2026,date(2026,2,28),date(2026,10,24))],"292"),("matched",2026))

    def test_historic_without_api_equivalent(self):
        self.assertEqual(classify((2008,2009),[(2018,date(2018,9,1),date(2019,5,1))],"143"),("no_api_equivalent",None))

    def test_concacaf_anomalous_year_not_inferred(self):
        self.assertEqual(classify((2026,2027),[(2025,date(2026,9,23),date(2026,11,18))],"536"),("no_api_equivalent",None))

    def test_unparsed(self):
        self.assertEqual(classify(None,[],"1"),("unparsed",None))
