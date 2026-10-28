from django.test import SimpleTestCase
from provider_data.management.commands.match_provider_countries import match_country_facts


class CountryOnlyMatchingTests(SimpleTestCase):
    def test_country_code_unique(self):
        m, a, b = match_country_facts(
            {"Brazil":({"BR"}, {"brazil"})},
            {"BR":({"BR"}, set())})
        self.assertEqual([(x["bsd"],x["api"]) for x in m],[("Brazil","BR")])

    def test_missing_fact_stays_unmatched(self):
        m, a, b = match_country_facts(
            {"Brasil":(set(),{"brasil"})}, {"BR":({"BR"},set())})
        self.assertEqual(m,[])
        self.assertEqual(a,["Brasil"])

    def test_conflicting_codes_rejected(self):
        m, a, b = match_country_facts(
            {"Country A":({"AA"},{"common"})},
            {"Country B":({"BB"},{"common"})})
        self.assertEqual(m,[])

    def test_duplicated_country_code_not_guessed(self):
        m, a, b = match_country_facts(
            {"A":({"BR"},set()),"B":({"BR"},set())},
            {"BR":({"BR"},set())})
        self.assertEqual(m,[])
