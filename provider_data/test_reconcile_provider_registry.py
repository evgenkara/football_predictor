from django.test import SimpleTestCase
from provider_data.management.commands.reconcile_provider_registry import reconcile_claims


class UnifiedRegistryTests(SimpleTestCase):
    def test_two_providers_same_canonical_identity_is_allowed(self):
        rows = [
            ("bsd_football","team","17",100,True,"accepted"),
            ("api_football","team","982",100,True,"accepted"),
        ]
        totals, conflicts = reconcile_claims(rows)
        self.assertEqual(totals[("team","verified")],2)
        self.assertEqual(conflicts,[])

    def test_two_bsd_native_ids_claim_same_team_is_conflict(self):
        rows = [
            ("bsd_football","team","17",100,True,"accepted"),
            ("bsd_football","team","18",100,True,"accepted"),
        ]
        _, conflicts = reconcile_claims(rows)
        self.assertEqual(conflicts[0][0],"reverse")

    def test_unverified_claim_not_counted_as_identity(self):
        rows = [
            ("bsd_football","player","123",12,False,"unresolved"),
        ]
        totals, conflicts = reconcile_claims(rows)
        self.assertEqual(totals[("player","verified")],0)
        self.assertEqual(conflicts,[])
