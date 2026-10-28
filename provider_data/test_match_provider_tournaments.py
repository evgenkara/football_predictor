from django.test import SimpleTestCase
from provider_data.management.commands.match_provider_tournaments import candidates_from_catalog


class CountryTournamentTests(SimpleTestCase):
    def test_unique_country_and_name(self):
        sources=[{"id":"b1","country":"Brazil","name":"Serie A"}]
        api=[{"canonical":7,"country":"Brazil","name":"Serie A"}]
        ready,stats=candidates_from_catalog(sources,api,{},{"Brazil":"Brazil"})
        self.assertEqual([(x[0],x[1]) for x in ready],[("b1",7)])

    def test_same_league_name_different_countries(self):
        sources=[{"id":"b1","country":"Brazil","name":"Serie A"}]
        api=[{"canonical":7,"country":"Italy","name":"Serie A"}]
        ready,_=candidates_from_catalog(sources,api,{},{"Brazil":"Brazil"})
        self.assertEqual(ready,[])

    def test_verified_tournament_is_not_rewritten(self):
        sources=[{"id":"b1","country":"Brazil","name":"Serie A"}]
        api=[{"canonical":8,"country":"Brazil","name":"Serie A"}]
        ready,stats=candidates_from_catalog(sources,api,{"b1":7},{"Brazil":"Brazil"})
        self.assertEqual(ready,[])
        self.assertEqual(stats["verified_conflict"],1)

    def test_ambiguous_native_league_refused(self):
        sources=[{"id":"b1","country":"Brazil","name":"Serie A"}]
        api=[{"canonical":7,"country":"Brazil","name":"Serie A"},
             {"canonical":8,"country":"Brazil","name":"Serie A"}]
        ready,_=candidates_from_catalog(sources,api,{},{"Brazil":"Brazil"})
        self.assertEqual(ready,[])
