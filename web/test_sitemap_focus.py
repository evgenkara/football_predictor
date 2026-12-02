"""Search discovery cohorts are bounded; archived sitemap URLs are retained."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, SimpleTestCase, RequestFactory
from django.http import Http404
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from web.seo_views import sitemap_focus, sitemap_index
from web.services.sitemap_focus import build_focus_cohorts, detailed_player_ids
from web.services.sitemap_focus_snapshot import write_focus_snapshot


class FocusCohortTests(TestCase):
    def test_recent_fixtures_and_active_tournaments(self):
        now = timezone.now()
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")

        def fixture(name, offset, status="scheduled"):
            tournament = Tournament.objects.create(name=name)
            season = Season.objects.create(tournament=tournament, name="2026")
            return Match.objects.create(
                tournament=tournament, season=season, home_team=home, away_team=away,
                start_timestamp=now + timedelta(days=offset), status=status,
            )

        recent = fixture("Recent", -3)
        future = fixture("Upcoming", 10)
        inactive = fixture("Inactive", -300)
        active = fixture("Season", -30)
        cancelled = fixture("Cancelled", 1, "CANC")
        with patch("web.services.sitemap_focus.detailed_player_ids", return_value={2, 3, 8}):
            result = build_focus_cohorts([1, 2, 3], now)
        self.assertEqual(result["players"], [2, 3])
        self.assertEqual(result["matches"], sorted([recent.pk, future.pk]))
        self.assertEqual(result["tournaments"],
                         sorted([recent.tournament_id, future.tournament_id, active.tournament_id]))
        self.assertNotIn(inactive.pk, result["matches"])
        self.assertNotIn(cancelled.pk, result["matches"])

    def test_priority_players_require_exact_native_id_bio_and_verified_season(self):
        from provider_data.product_delivery import identity_hash
        from provider_data.product_models import ProviderProductEntity

        def save(pid, player, stats, provider="api_football"):
            endpoint = "/players"
            ProviderProductEntity.objects.create(
                identity_hash=identity_hash(provider, "player", str(pid), endpoint),
                provider_slug=provider, entity_type="player", external_id=str(pid),
                source_endpoint=endpoint, source_pointer="/response/0",
                source_observation_id=pid, source_receipt_id=pid,
                observed_at=timezone.now(), raw_sha256="a" * 64,
                data={"player": player, "statistics": stats},
            )

        stats = [{"team": {"name": "Club"}, "league": {"name": "League", "season": 2026}}]
        save(101, {"id": 101, "name": "Complete", "nationality": "Ukraine"}, stats)
        save(102, {"id": 102, "name": "Bio only", "nationality": "Spain"}, [])
        save(103, {"id": 103, "name": "Stats only"}, stats)
        save(104, {"id": 999, "name": "Wrong ID", "nationality": "Ukraine"}, stats)
        save(105, {"id": 105, "name": "Wrong stats", "nationality": "Ukraine"}, [{}])
        save(106, {"id": 106, "name": "Other provider", "nationality": "Ukraine"}, stats, "other")
        self.assertEqual(detailed_player_ids(), {101})


class FocusSitemapTests(SimpleTestCase):
    def test_focused_children_are_canonical_partitioned_and_read_from_disk(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "focus.json"
            write_focus_snapshot({"tournaments": [8], "matches": [9, 10],
                                  "players": [11, 12, 13]}, path)
            request = RequestFactory().get("/sitemap.xml")
            with (
                patch("web.services.sitemap_focus_snapshot.FOCUS_PATH", path),
                patch("web.seo_views.SITEMAP_PAGE_SIZE", 2),
                patch("web.seo_views.Team.objects.count", return_value=2),
                patch("web.seo_views.Match.objects.count", return_value=4),
                patch("web.seo_views._sitemap_player_ids", return_value=[11, 12, 13, 14]),
            ):
                index = sitemap_index(request)
                for child in ("focus-tournaments-1", "focus-matches-1", "focus-players-2",
                              "matches-2", "players-2", "teams-1"):
                    self.assertIn(f"sitemap-{child}.xml".encode(), index.content)
                for kind, expected in (("tournaments", "/tournaments/8/"),
                                       ("matches", "/match/9/"), ("players", "/player/11/")):
                    response = sitemap_focus(request, 1, kind)
                    self.assertIn(("https://magicscore.pro" + expected).encode(), response.content)
                    self.assertNotIn(b"?", response.content.split(b"?>", 1)[1])
                with self.assertRaises(Http404):
                    sitemap_focus(request, 2, "tournaments")

    def test_missing_focus_does_not_break_archive_index(self):
        request = RequestFactory().get("/sitemap.xml")
        with (
            patch("web.seo_views.read_focus_snapshot", return_value=None),
            patch("web.seo_views.Team.objects.count", return_value=1),
            patch("web.seo_views.Match.objects.count", return_value=1),
            patch("web.seo_views._sitemap_player_ids", return_value=[1]),
        ):
            response = sitemap_index(request)
            self.assertIn(b"sitemap-players-1.xml", response.content)
            self.assertNotIn(b"sitemap-focus-", response.content)
