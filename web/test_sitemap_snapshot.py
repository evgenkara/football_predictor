"""Sitemap snapshot regression tests: identical IDs, no hot-path DB scan."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase

from web.seo_views import sitemap_index, sitemap_players
from web.services.sitemap_players_snapshot import (
    read_player_ids_snapshot,
    write_player_ids_snapshot,
)


class SitemapSnapshotTests(SimpleTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "players.json"
        self.path_override = patch(
            "web.services.sitemap_players_snapshot.SNAPSHOT_PATH", self.path
        )
        self.path_override.start()
        self.addCleanup(self.path_override.stop)
        self.request = RequestFactory().get("/sitemap.xml")

    def test_atomic_snapshot_and_replace(self):
        write_player_ids_snapshot([3, 25, 91])
        self.assertEqual(read_player_ids_snapshot(), (3, 25, 91))
        self.assertEqual(json.loads(self.path.read_text())["version"], 1)
        with self.assertRaises(ValueError):
            write_player_ids_snapshot([])
        self.assertEqual(read_player_ids_snapshot(), (3, 25, 91))
        write_player_ids_snapshot([3, 25, 91, 120])
        self.assertEqual(read_player_ids_snapshot(), (3, 25, 91, 120))

    def test_index_uses_snapshot_without_querying_player_table(self):
        write_player_ids_snapshot([3, 25, 91])
        with (
            patch("web.seo_views._published_native_player_ids",
                  side_effect=AssertionError("unexpected full player SQL scan")),
            patch("web.seo_views.Team.objects.count", return_value=12),
            patch("web.seo_views.Match.objects.count", return_value=10),
        ):
            response = sitemap_index(self.request)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"sitemap-players-1.xml", response.content)
        self.assertIn(b"sitemap-teams-1.xml", response.content)

    def test_player_pages_use_shared_snapshot_and_preserve_order(self):
        write_player_ids_snapshot([3, 25, 91])
        with (
            patch("web.seo_views._published_native_player_ids",
                  side_effect=AssertionError("unexpected full player SQL scan")),
            patch("web.seo_views.SITEMAP_PAGE_SIZE", 2),
        ):
            first = sitemap_players(self.request, 1)
            second = sitemap_players(self.request, 2)
            with self.assertRaises(Http404):
                sitemap_players(self.request, 3)
        self.assertIn(b"/player/3/", first.content)
        self.assertIn(b"/player/25/", first.content)
        self.assertNotIn(b"/player/91/", first.content)
        self.assertIn(b"/player/91/", second.content)

    def test_missing_snapshot_keeps_existing_fallback(self):
        with patch(
            "web.seo_views._published_native_player_ids", return_value=[12, 13]
        ) as query:
            response = sitemap_players(self.request, 1)
        self.assertIn(b"/player/12/", response.content)
        query.assert_called_once_with()

    def test_corrupt_snapshot_falls_back_safely(self):
        self.path.write_text("[]", encoding="utf-8")
        self.assertIsNone(read_player_ids_snapshot())
        self.path.write_text("{bad-json", encoding="utf-8")
        self.assertIsNone(read_player_ids_snapshot())

    def test_rejects_large_unexpected_shrink_without_overwrite(self):
        write_player_ids_snapshot([1, 2, 3, 4, 5, 6])
        with self.assertRaises(ValueError):
            write_player_ids_snapshot([1, 2])
        self.assertEqual(read_player_ids_snapshot(), (1, 2, 3, 4, 5, 6))
