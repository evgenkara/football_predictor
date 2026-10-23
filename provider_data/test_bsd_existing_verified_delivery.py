"""Regression: reproducible old BSD facts are safely exported, never rewritten."""
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import import_product_payload, read_product_payload
from provider_data.management.commands.export_existing_verified_bsd_history import (
    preview_verified_existing,
)
from provider_data.management.commands.export_verified_bsd_history import SOURCE_VERSION
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderMatchStatisticsObservation,
    ProviderMatchLineupObservation, ProviderLineupPlayerObservation,
    ProviderRawSnapshot,
)
from provider_data.services.multisource_match_center import (
    VERSION, lineup_rows, statistics_rows,
)


class ProvenExistingBSDDeliveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD", is_enabled=True)
        league = Tournament.objects.create(name="Existing BSD League")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Verified North")
        away = Team.objects.create(name="Verified South")
        self.match = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(days=9),
            status="finished", home_score=2, away_score=1,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match, external_match_id="99110",
            external_home_team_id="10", external_away_team_id="11",
            external_home_name=home.name, external_away_name=away.name,
            source_kickoff=self.match.start_timestamp, is_safe=True, is_verified=True,
        )
        old_stamp = self.match.start_timestamp + timedelta(hours=3)
        archive_stamp = self.match.start_timestamp + timedelta(hours=4)
        self.legacy = {}
        self.archive = {}
        for kind, capability in (("statistics", "team_match_stats"), ("lineups", "lineups")):
            old = ProviderRawSnapshot.objects.create(
                provider=self.bsd, capability=capability,
                external_match_id=self.link.external_match_id,
                semantic_status="success", fetched_at=old_stamp,
            )
            archived = ProviderRawSnapshot.objects.create(
                provider=self.bsd, capability=capability,
                external_match_id=self.link.external_match_id,
                semantic_status="success", fetched_at=archive_stamp,
                collector_version=SOURCE_VERSION,
            )
            self.archive[kind] = archived
            self.legacy[kind] = old
            if kind == "statistics":
                for snap, shots in ((old, 7), (archived, 7)):
                    ProviderMatchStatisticsObservation.objects.create(
                        provider=self.bsd, match=self.match,
                        external_match_id=self.link.external_match_id,
                        snapshot=snap, normalization_version="bsd_stats_v1",
                        available_pair_count=2,
                        stats={"home_shots": shots, "away_shots": 3,
                               "home_corners": 4, "away_corners": 1},
                    )
            else:
                for snap in (old, archived):
                    obs = ProviderMatchLineupObservation.objects.create(
                        provider=self.bsd, match=self.match,
                        external_match_id=self.link.external_match_id,
                        snapshot=snap, normalization_version="bsd_lineups_v1",
                        home_formation="4-4-2", away_formation="4-3-3",
                        home_starter_count=8, away_starter_count=8,
                    )
                    for side in ("home", "away"):
                        for i in range(8):
                            ProviderLineupPlayerObservation.objects.create(
                                lineup=obs, provider=self.bsd, match=self.match,
                                external_match_id=self.link.external_match_id,
                                side=side, row_index=i, starter=True,
                                external_player_id=f"{side}:{i}",
                                player_name=f"{side.title()} Player {i}",
                                shirt_number=str(i + 1), lineup_position="M",
                            )
            obs = (ProviderMatchStatisticsObservation if kind == "statistics"
                   else ProviderMatchLineupObservation).objects.get(snapshot=old)
            response = (statistics_rows(obs, self.match) if kind == "statistics"
                        else lineup_rows(obs, self.match))
            RawMatchData.objects.create(
                match=self.match, provider="bsd_football", data_type=kind,
                data={"response": response, "_source": {
                    "provider": "bsd_football",
                    "external_match_id": self.link.external_match_id,
                    "snapshot_id": old.pk, "snapshot_fetched_at": old_stamp.isoformat(),
                    "normalizer": VERSION,
                    "source_normalizer": obs.normalization_version,
                }},
            )

    def test_existing_verified_old_source_exports_without_overwrite_or_http(self):
        original = {
            obj.pk: obj.data for obj in RawMatchData.objects.all()
        }
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            results, counters = preview_verified_existing(now=self.now)
            self.assertEqual(len(results), 2)
            self.assertEqual(counters["verified_raw"], 2)
            self.assertEqual(counters["verified_matches"], 1)
            command_out = StringIO()
            call_command("export_existing_verified_bsd_history", stdout=command_out)
            self.assertIn('"verified_raw": 2', command_out.getvalue())
            with TemporaryDirectory() as folder:
                output = Path(folder) / "verified-existing.gz"
                applied = StringIO()
                call_command(
                    "export_existing_verified_bsd_history", "--apply", "--output",
                    str(output), stdout=applied,
                )
                payload = read_product_payload(output)
                self.assertEqual(payload["schema_version"], 5)
                self.assertEqual(len(payload["sections"]["football.Match"]["rows"]), 1)
                exported = payload["sections"]["football.RawMatchData"]["rows"]
                self.assertEqual(len(exported), 2)
                self.assertEqual({row["id"] for row in exported}, set(original))
                self.assertEqual(
                    {row["data_type"] for row in exported}, {"statistics", "lineups"}
                )
                imported = import_product_payload(payload, dry_run=True)
                self.assertEqual(imported["football.RawMatchData"]["updated"], 0)
        self.assertEqual(
            {obj.pk: obj.data for obj in RawMatchData.objects.all()}, original
        )

    def test_existing_snapshot_conflicting_values_are_not_replaced(self):
        old = RawMatchData.objects.get(match=self.match, data_type="statistics")
        old.data["response"][0]["statistics"][0]["value"] = 200
        old.save(update_fields=["data"])
        rows, stats = preview_verified_existing(now=self.now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["content_not_reproducible"], 1)
        self.assertEqual(rows[0].data_type, "lineups")

    def test_unverified_match_prevents_export_of_both_kinds(self):
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        rows, stats = preview_verified_existing(now=self.now)
        self.assertEqual(rows, [])
        self.assertEqual(stats["selected_matches"], 0)

    def test_tampered_source_timestamp_and_identity_are_blocked(self):
        stats = RawMatchData.objects.get(data_type="statistics")
        data = dict(stats.data)
        source = dict(data["_source"])
        source["snapshot_fetched_at"] = self.now.isoformat()
        data["_source"] = source
        stats.data = data
        stats.save(update_fields=["data"])
        rows, info = preview_verified_existing(now=self.now)
        self.assertEqual(info["time_or_source_conflict"], 1)
        self.assertEqual(len(rows), 1)

    def test_unchanged_archived_row_is_not_exported_again(self):
        original = RawMatchData.objects.get(data_type="statistics")
        obs = ProviderMatchStatisticsObservation.objects.get(
            snapshot=self.archive["statistics"]
        )
        original.data = {
            "response": statistics_rows(obs, self.match),
            "_source": {
                **original.data["_source"],
                "snapshot_id": obs.snapshot_id,
                "snapshot_fetched_at": obs.snapshot.fetched_at.isoformat(),
            },
        }
        original.save(update_fields=["data"])
        rows, stats = preview_verified_existing(now=self.now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["already_archive_delivered"], 1)

    def test_cursor_and_input_bounds(self):
        rows, stats = preview_verified_existing(
            after_match_id=self.match.pk, now=self.now,
        )
        self.assertEqual(stats["selected_matches"], 0)
        self.assertFalse(rows)
        for args in ({"days": 0}, {"limit": 101}, {"after_match_id": -1}):
            with self.assertRaises(ValueError):
                preview_verified_existing(**args)

    def test_newer_archive_disagreement_prevents_legacy_delivery(self):
        newer = ProviderMatchStatisticsObservation.objects.get(
            snapshot=self.archive["statistics"]
        )
        newer.stats = {**newer.stats, "home_shots": 9}
        newer.save(update_fields=["stats"])
        rows, stats = preview_verified_existing(now=self.now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["archive_stat_conflict"], 1)
        self.assertEqual(rows[0].data_type, "lineups")

    def test_newer_archive_xi_disagreement_prevents_delivery(self):
        archive = ProviderMatchLineupObservation.objects.get(
            snapshot=self.archive["lineups"]
        )
        player = archive.players.filter(side="home", starter=True).first()
        player.player_name = "Incorrect Replacement"
        player.save(update_fields=["player_name"])
        rows, stats = preview_verified_existing(now=self.now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["archive_xi_conflict"], 1)
        self.assertEqual(rows[0].data_type, "statistics")
