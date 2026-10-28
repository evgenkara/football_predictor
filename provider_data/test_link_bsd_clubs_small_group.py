from django.test import SimpleTestCase
from provider_data.management.commands.link_bsd_clubs_small_group import select_permutation

class SmallGroupTests(SimpleTestCase):
    def test_one_missing_team(self):
        self.assertEqual(select_permutation(["bsd1"],{101},{("bsd1",101):1}),{"bsd1":101})

    def test_two_clubs_with_unique_independent_edges(self):
        self.assertEqual(select_permutation(["a","b"],{1,2},{
            ("a",1):2,("a",2):0,("b",1):0,("b",2):1}),{"a":1,"b":2})

    def test_three_clubs(self):
        self.assertEqual(select_permutation(["a","b","c"],{1,2,3},{
            ("a",1):1,("b",3):1,("c",2):1}),{"a":1,"b":3,"c":2})

    def test_ambiguous_permutations_rejected(self):
        self.assertEqual(select_permutation(["a","b"],{1,2},{
            ("a",1):1,("a",2):1,("b",1):1,("b",2):1}),{})

    def test_bare_roster_elimination_not_enough(self):
        self.assertEqual(select_permutation(["a"],{1},{}),{})

    def test_different_roster_sizes(self):
        self.assertEqual(select_permutation(["a"],{1,2},{("a",1):1}),{})

from provider_data.management.commands.link_bsd_clubs_small_group import resolve_roster_only

class RosterFallbackTests(SimpleTestCase):
    def test_one_remaining_in_large_league(self):
        self.assertEqual(resolve_roster_only(["bsd"],{99},{"bsd":"Unknown"},{99:"Other"},17),{"bsd":99})

    def test_one_remaining_with_only_one_known_is_not_safe(self):
        self.assertEqual(resolve_roster_only(["bsd"],{99},{"bsd":"Unknown"},{99:"Other"},1),{})

    def test_two_missing_with_distinct_name_equivalence(self):
        self.assertEqual(resolve_roster_only(["a","b"],{1,2},
            {"a":"Atlético Norte","b":"Sporting Oeste"},
            {1:"Atletico Norte",2:"Sporting Oeste"},16),{"a":1,"b":2})

    def test_ambiguous_name_mapping_rejected(self):
        self.assertEqual(resolve_roster_only(["a","b"],{1,2},
            {"a":"Club","b":"Club"},{1:"Club",2:"Club"},16),{})
