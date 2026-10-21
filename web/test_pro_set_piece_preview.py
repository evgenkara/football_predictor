"""PRO set-piece UI integration: source cutoff, data coverage and paywall."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    ExternalTeamId, Match, MatchStatistics, RawMatchData, Season, Team, Tournament,
)
from web.services.pro_set_piece_preview import set_piece_preview


class ProSetPiecePreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(name="Count Test League")
        cls.season = Season.objects.create(
            name="2026", tournament=cls.league,
        )
        cls.teams = [Team.objects.create(name=f"Count Team {i}")
                     for i in range(1, 7)]
        for team in cls.teams:
            ExternalTeamId.objects.create(
                team=team, provider="api_football", external_id=str(team.pk + 10000),
            )
        cls.kickoff = timezone.now() + timedelta(days=2)
        cls.target = Match.objects.create(
            home_team=cls.teams[0], away_team=cls.teams[1],
            tournament=cls.league, season=cls.season,
            start_timestamp=cls.kickoff, status="NS",
        )
        for i in range(60):
            home, away = (
                (cls.teams[0], cls.teams[2]) if i % 3 == 0 else
                (cls.teams[3], cls.teams[1]) if i % 3 == 1 else
                (cls.teams[4], cls.teams[5])
            )
            historical = Match.objects.create(
                home_team=home, away_team=away,
                tournament=cls.league, season=cls.season,
                start_timestamp=cls.kickoff - timedelta(days=100-i),
                status="FT", home_score=1, away_score=1,
            )
            raw = RawMatchData.objects.create(
                match=historical, provider="api_football",
                data_type="statistics", data={"response": [
                    {"team": {"id": home.pk + 10000}, "statistics": [
                        {"type": "Corner Kicks", "value": 3+i % 5},
                        {"type": "Yellow Cards", "value": 1+i % 3},
                    ]},
                    {"team": {"id": away.pk + 10000}, "statistics": [
                        {"type": "Corner Kicks", "value": 2+i % 4},
                        {"type": "Yellow Cards", "value": 1+i % 4},
                    ]},
                ]},
            )
            MatchStatistics.objects.create(
                match=historical, provider="api_football",
                raw_source=raw, home_corners=3+i % 5,
                away_corners=2+i % 4,
                home_yellow_cards=1+i % 3,
                away_yellow_cards=1+i % 4,
            )

    def test_saved_archive_reindex_increases_usable_history_without_http(self):
        import gzip
        import hashlib
        import json
        from io import StringIO
        from django.core.management import call_command
        from football.models import ExternalMatchId
        from provider_data.models import Provider
        from provider_data.archive_models import (
            ProviderArchiveReceipt, ProviderArchiveTask,
            ProviderArchiveEntityObservation,
        )

        raw_rows = list(RawMatchData.objects.filter(
            match__tournament=self.league, data_type="statistics",
        ).values("match_id", "data", "match__start_timestamp"))
        self.assertEqual(len(raw_rows), 60)
        RawMatchData.objects.filter(
            match__tournament=self.league, data_type="statistics",
        ).delete()

        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        for index, source in enumerate(raw_rows):
            native_fixture = 800000 + index
            ExternalMatchId.objects.create(
                provider="api_football",
                match_id=source["match_id"],
                external_id=str(native_fixture),
            )
            task = ProviderArchiveTask.objects.create(
                provider=provider,
                endpoint="/fixtures/statistics",
                params={"fixture": native_fixture},
                request_hash=hashlib.sha256(str(native_fixture).encode()).hexdigest(),
            )
            payload = source["data"]
            wire = json.dumps(payload).encode()
            ProviderArchiveReceipt.objects.create(
                provider=provider, task=task,
                endpoint="/fixtures/statistics",
                params={"fixture": native_fixture},
                observed_at=source["match__start_timestamp"] + timedelta(hours=4),
                http_status=200, payload_json_valid=True,
                raw_body_gzip=gzip.compress(wire),
                raw_body_size=len(wire),
                raw_sha256=hashlib.sha256(wire).hexdigest(),
            )

        as_of = timezone.now()
        self.assertIsNone(set_piece_preview(self.target, as_of=as_of)["corners"])
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            dry = StringIO()
            call_command("reindex_set_piece_archive",
                         max_receipts=100, stdout=dry)
            self.assertEqual(json.loads(dry.getvalue())["qualified_unindexed_receipts"], 60)
            self.assertEqual(ProviderArchiveEntityObservation.objects.count(), 0)

            out = StringIO()
            call_command("reindex_set_piece_archive",
                         max_receipts=100, apply=True, stdout=out)
            report = json.loads(out.getvalue())
            self.assertEqual(report["new_archive_index_rows"], 60)
            self.assertEqual(report["usable_matched_before"], 0)
            self.assertEqual(report["usable_matched_after"], 60)
            self.assertEqual(report["new_usable_matched"], 60)
            self.assertEqual(report["provider_http"], 0)

            result = set_piece_preview(self.target, as_of=as_of)
            self.assertIsNotNone(result["corners"])
            self.assertIsNotNone(result["yellow_cards"])
            second = StringIO()
            call_command("reindex_set_piece_archive",
                         max_receipts=100, apply=True, stdout=second)
            self.assertEqual(json.loads(second.getvalue())["new_archive_index_rows"], 0)
            self.assertEqual(ProviderArchiveEntityObservation.objects.count(), 60)

    def test_canonical_raw_fallback_when_normalized_stats_absent(self):
        frozen_as_of = timezone.now()
        prior = set_piece_preview(self.target, as_of=frozen_as_of)
        self.assertIsNotNone(prior["corners"])
        self.assertIsNotNone(prior["yellow_cards"])
        MatchStatistics.objects.all().delete()
        self.assertEqual(set_piece_preview(self.target, as_of=frozen_as_of), prior)

    def test_verified_product_sync_stats_rescue_unpopulated_normalized_table(self):
        from provider_data.product_models import ProviderProductEntity
        from django.utils import timezone
        frozen_as_of = timezone.now()
        original = set_piece_preview(self.target, as_of=frozen_as_of)
        raws = list(RawMatchData.objects.filter(
            data_type="statistics", match__tournament=self.league,
        ).values("match_id", "data"))
        RawMatchData.objects.filter(
            data_type="statistics", match__tournament=self.league,
        ).delete()  # test DB only; cascade drops all normalized rows
        for index, item in enumerate(raws):
            ProviderProductEntity.objects.create(
                identity_hash=f"{index+1:064x}",
                provider_slug="api_football",
                entity_type="match_statistics",
                external_id=str(700000+index),
                source_endpoint="/fixtures/statistics",
                source_observation_id=index + 1,
                source_receipt_id=index + 1,
                observed_at=frozen_as_of - timedelta(microseconds=1),
                raw_sha256="1"*64,
                data={"fixture_id": 700000+index,
                      "response": item["data"]["response"]},
                canonical_model="football.match",
                canonical_id=item["match_id"],
            )
        self.assertEqual(set_piece_preview(self.target, as_of=frozen_as_of), original)

    def test_wrong_provider_team_id_cannot_generate_false_stats(self):
        from predictions.services.pro_set_piece_history import parse_provider_fixture_stats
        valid = {"response": [
            {"team": {"id": 11}, "statistics": [
                {"type": "Corner Kicks", "value": 4},
                {"type": "Yellow Cards", "value": 0},
            ]},
            {"team": {"id": 22}, "statistics": [
                {"type": "Corner Kicks", "value": 8},
                {"type": "Yellow Cards", "value": None},
            ]},
        ]}
        self.assertEqual(parse_provider_fixture_stats(
            valid, home_native="11", away_native="22",
        )["home_yellow_cards"], 0)
        self.assertIsNone(parse_provider_fixture_stats(
            valid, home_native="11", away_native="22",
        )["away_yellow_cards"])
        self.assertIsNone(parse_provider_fixture_stats(
            valid, home_native="11", away_native="33",
        ))
        self.assertIsNone(parse_provider_fixture_stats(
            {"response": [valid["response"][0]] * 2},
            home_native="11", away_native="22",
        ))

    def test_only_completed_past_matches_affect_probabilities(self):
        frozen_as_of = timezone.now()
        prior = set_piece_preview(self.target, as_of=frozen_as_of)
        self.assertIsNotNone(prior["corners"])
        self.assertIsNotNone(prior["yellow_cards"])
        latest = Match.objects.create(
            home_team=self.teams[0], away_team=self.teams[1],
            tournament=self.league, season=self.season,
            start_timestamp=self.kickoff - timedelta(hours=2),
            status="FT", home_score=2, away_score=2,
        )
        raw = RawMatchData.objects.create(
            match=latest, provider="api_football",
            data_type="statistics", data={"response": []},
        )
        MatchStatistics.objects.create(
            match=latest, provider="api_football", raw_source=raw,
            home_corners=50, away_corners=50,
            home_yellow_cards=50, away_yellow_cards=50,
        )
        self.assertEqual(set_piece_preview(self.target, as_of=frozen_as_of), prior)

    def test_prospective_snapshot_respects_creation_time_and_is_immutable(self):
        from django.core.management import call_command
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json

        old_as_of = timezone.now() - timedelta(hours=1)
        preview = set_piece_preview(self.target, as_of=old_as_of)
        self.assertIsNone(preview["corners"])
        self.assertIsNone(preview["yellow_cards"])
        with TemporaryDirectory() as td:
            buf = StringIO()
            call_command(
                "record_pro_set_pieces", output_dir=td,
                max_hours_ahead=72, limit=10,
                stdout=buf,
            )
            dry = json.loads(buf.getvalue())
            self.assertEqual(dry["ready"], 1)
            self.assertEqual(dry["written"], 0)
            self.assertEqual(list(Path(td).glob("*.json")), [])
            buf = StringIO()
            call_command(
                "record_pro_set_pieces", output_dir=td,
                max_hours_ahead=72, limit=10, apply=True,
                stdout=buf,
            )
            result = json.loads(buf.getvalue())
            self.assertEqual(result["written"], 1)
            file = next(Path(td).glob("*.json"))
            first = file.read_bytes()
            saved = json.loads(first)
            self.assertEqual(saved["match_id"], self.target.pk)
            self.assertEqual(saved["status"], "SHADOW_NOT_QUALIFIED")
            self.assertLess(saved["generated_at"], saved["kickoff"])
            self.assertLessEqual(saved["data_cutoff"], saved["generated_at"])
            self.assertIsNotNone(saved["predictions"]["corners"])
            self.assertIsNotNone(saved["predictions"]["yellow_cards"])
            buf = StringIO()
            call_command(
                "record_pro_set_pieces", output_dir=td,
                max_hours_ahead=72, limit=10, apply=True,
                stdout=buf,
            )
            retry = json.loads(buf.getvalue())
            self.assertEqual(retry["already"], 1)
            self.assertEqual(retry["written"], 0)
            self.assertEqual(file.read_bytes(), first)

    def test_free_page_avoids_probability_and_data_query(self):
        with patch("web.views.set_piece_preview",
                   side_effect=AssertionError("Free users cannot fetch count model")):
            page = self.client.get(reverse("web:match-detail",
                                           args=[self.target.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "data-pro-set-piece-markets")
        self.assertIsNone(page.context["experimental_counts"])

    def test_pro_page_shows_both_experimental_market_families(self):
        entitlement = SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        )
        with patch(
            "predictions.services.product_entitlements."
            "ProductEntitlementService.for_user",
            return_value=entitlement,
        ), patch("requests.sessions.Session.request",
                 side_effect=AssertionError("No external provider HTTP")):
            page = self.client.get(reverse("web:match-detail",
                                           args=[self.target.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-pro-set-piece-markets')
        self.assertContains(page, 'data-market="corners"')
        self.assertContains(page, 'data-market="yellow-cards"')
        self.assertContains(page, "7.5")
        self.assertContains(page, "4.5")
        self.assertContains(page, "Экспериментально")
