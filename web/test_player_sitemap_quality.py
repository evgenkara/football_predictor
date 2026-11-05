"""No DB: stable classification and never-shrink-by-accident gates."""
from django.test import SimpleTestCase

from web.services.player_sitemap_quality import (
    classify_rendered_profile, release_gate, summarize,
)


class PlayerSitemapQualityTests(SimpleTestCase):
    def test_name_only_is_minimal(self):
        result = classify_rendered_profile({"player": {"name": "Player"}})
        self.assertEqual(result["grade"], "minimal")
        self.assertEqual(result["missing"], ["biography", "career"])

    def test_rendered_api_profile_plus_seasons_is_full(self):
        result = classify_rendered_profile({
            "player": {"name": "Player", "birth_date": "1999-01-01"},
            "career_by_season": [{"season": 2025, "team": "Club"}],
        })
        self.assertEqual(result["grade"], "full")

    def test_saved_membership_career_only_is_partial(self):
        self.assertEqual(classify_rendered_profile({
            "player": {"name": "Player"},
            "has_membership_history": True,
        })["grade"], "partial")

    def test_biography_only_is_partial(self):
        self.assertEqual(classify_rendered_profile({
            "player": {"name": "Player", "nationality": "Ukraine"},
        })["grade"], "partial")

    def test_cached_wikimedia_career_is_counted(self):
        self.assertEqual(classify_rendered_profile({
            "player": {"name": "Player", "height": "180 cm"},
            "wikimedia": {"career": [{"team": "Club"}]},
        })["grade"], "full")

    def test_transfer_only_does_not_qualify_as_full_seasonal_career(self):
        self.assertEqual(classify_rendered_profile({
            "player": {"name": "Player", "nationality": "Ukraine"},
            "transfers": [{"to_team": "Club"}],
        })["grade"], "partial")

    def test_empty_profile_is_unrenderable(self):
        self.assertEqual(classify_rendered_profile(None)["grade"], "unrenderable")
        self.assertEqual(classify_rendered_profile({"player": {"name": " "}})["grade"], "unrenderable")

    def test_incomplete_shadow_report_never_passes(self):
        public_ids = (1, 2, 3)
        rows = [{"id": 1, "grade": "full"}, {"id": 2, "grade": "partial"}]
        self.assertEqual(release_gate(public_ids, rows)["reason"], "incomplete_or_duplicate_coverage")

    def test_full_coverage_high_loss_is_rejected(self):
        ids = tuple(range(1, 21))
        rows = [{"id": i, "grade": "minimal" if i <= 2 else "full"} for i in ids]
        self.assertEqual(release_gate(ids, rows)["reason"], "excessive_candidate_shrink")

    def test_full_coverage_low_loss_does_not_publish(self):
        ids = tuple(range(1, 21))
        rows = [{"id": i, "grade": "minimal" if i == 1 else "full"} for i in ids]
        self.assertEqual(release_gate(ids, rows), {
            "approved": True, "reason": "shadow_gate_only_no_publication",
            "original": 20, "candidate": 19,
        })

    def test_aggregates(self):
        self.assertEqual(summarize([{"grade": "full"}, {"grade": "minimal"}]), {
            "full": 1, "partial": 0, "minimal": 1, "unrenderable": 0,
        })
