from django.test import SimpleTestCase
from provider_data.management.commands.bsd_tournament_graph import solve_graph


class TournamentGraphTests(SimpleTestCase):
    def test_unique_team_candidate_with_multiple_games(self):
        edges = [
            ("b1","b2","a1","a2","m1"),
            ("b1","b3","a1","a3","m2"),
            ("b1","b4","a1","a4","m3"),
        ]
        result, reasons = solve_graph(edges, {})
        self.assertEqual(result, {"b1":"a1"})

    def test_competing_team_destination_is_rejected(self):
        edges = [
            ("b1","b2","a1","a2","m1"),
            ("b1","b3","a1","a3","m2"),
            ("b1","b4","a1","a4","m3"),
            ("b1","b5","a9","a5","m4"),
        ]
        result, _ = solve_graph(edges, {})
        self.assertNotIn("b1", result)

    def test_verified_anchor_never_reassigned(self):
        edges = [("b1","b2","a9","a2","m1"),
                 ("b1","b3","a9","a3","m2"),
                 ("b1","b4","a9","a4","m3")]
        result, reasons = solve_graph(edges, {"b1":"a1"})
        self.assertNotIn("b1", result)
        self.assertGreater(reasons["anchor_conflict"], 0)

    def test_reverse_collision_rejected(self):
        edges = [("b1","z1","a1","t1","m1"),
                 ("b1","z2","a1","t2","m2"),
                 ("b1","z3","a1","t3","m3"),
                 ("b2","z4","a1","t4","m4"),
                 ("b2","z5","a1","t5","m5"),
                 ("b2","z6","a1","t6","m6")]
        result, _ = solve_graph(edges,{})
        self.assertNotIn("b1", result)
        self.assertNotIn("b2", result)
