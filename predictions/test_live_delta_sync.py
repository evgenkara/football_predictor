from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament, TournamentStandings
from predictions.services.product_sync import (
    build_live_delta_payload,
    import_product_payload,
)


class MagicscoreLiveDeltaTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Delta Fixture League")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Delta Home")
        away = Team.objects.create(name="Delta Away")
        self.match = Match.objects.create(
            tournament=tournament,
            season=season,
            home_team=home,
            away_team=away,
            start_timestamp=self.now - timedelta(minutes=35),
            status="live",
            home_score=1,
            away_score=0,
        )
        self.raw = RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type=RawMatchData.DataType.FIXTURE,
            data={"response": [{"fixture": {"id": 456, "status": {"short": "1H", "elapsed": 35}}}]},
        )

    def delta(self, explicit=None):
        return build_live_delta_payload(
            since=self.now - timedelta(minutes=30),
            now=self.now,
            explicit_match_ids=explicit,
        )

    def test_export_is_existing_schema_with_dependencies_and_raw(self):
        packet = self.delta()
        self.assertEqual(packet["kind"], "live_delta_v1")
        self.assertEqual(packet["schema_version"], 5)
        self.assertEqual(
            [r["id"] for r in packet["sections"]["football.Match"]["rows"]],
            [self.match.id],
        )
        self.assertEqual(
            [r["id"] for r in packet["sections"]["football.RawMatchData"]["rows"]],
            [self.raw.id],
        )
        self.assertEqual(len(packet["sections"]["football.Team"]["rows"]), 2)
        self.assertEqual(packet["sections"]["predictions.OfficialPick"]["rows"], [])

    def test_import_is_idempotent(self):
        packet = self.delta()
        first = import_product_payload(packet)
        second = import_product_payload(packet)
        self.assertEqual(first["football.Match"]["updated"], 0)
        self.assertEqual(second["football.Match"]["updated"], 0)
        self.assertEqual(second["football.RawMatchData"]["updated"], 0)

    def test_old_packet_does_not_overwrite_new_score_or_raw(self):
        old_packet = self.delta()
        next_time = self.now + timedelta(minutes=2)
        Match.objects.filter(pk=self.match.pk).update(
            status="finished", home_score=2, away_score=1, updated_at=next_time,
        )
        RawMatchData.objects.filter(pk=self.raw.pk).update(
            data={"response": [{"fixture": {"id": 456, "status": {"short": "FT"}}}]},
            fetched_at=next_time,
        )
        import_product_payload(old_packet)
        self.match.refresh_from_db()
        self.raw.refresh_from_db()
        self.assertEqual(self.match.status, "finished")
        self.assertEqual((self.match.home_score, self.match.away_score), (2, 1))
        self.assertEqual(self.raw.data["response"][0]["fixture"]["status"]["short"], "FT")


    def test_standings_delta_sends_finished_league_without_new_match_update(self):
        # FT already shipped, then the provider publishes updated standings.
        Match.objects.filter(pk=self.match.pk).update(
            status="finished",
            home_score=2,
            away_score=0,
            updated_at=self.now - timedelta(minutes=35),
        )
        RawMatchData.objects.filter(pk=self.raw.pk).update(
            fetched_at=self.now - timedelta(minutes=35),
        )
        table = TournamentStandings.objects.create(
            tournament=self.match.tournament,
            season=self.match.season,
            provider="api_football",
            league_external_id="140",
            season_external_id="2026",
            fetched_at=self.now - timedelta(minutes=2),
            data={"response": [{"league": {"standings": [[
                {"rank": 1, "team": {"id": 7}, "points": 9}
            ]]}}]},
        )
        packet = self.delta()
        self.assertEqual(
            [x["id"] for x in packet["sections"]["football.TournamentStandings"]["rows"]],
            [table.pk],
        )
        # The FK dependency is delivered even with no changed Match/RAW rows.
        self.assertIn(
            self.match.pk,
            [row["id"] for row in packet["sections"]["football.Match"]["rows"]],
        )
        self.assertEqual(import_product_payload(packet)["football.TournamentStandings"]["updated"], 0)
        self.assertEqual(
            import_product_payload(packet)["football.TournamentStandings"]["updated"], 0
        )

    def test_old_standings_packet_cannot_regress_newer_table(self):
        table = TournamentStandings.objects.create(
            tournament=self.match.tournament,
            season=self.match.season,
            provider="api_football",
            league_external_id="140",
            season_external_id="2026",
            fetched_at=self.now - timedelta(minutes=3),
            data={"response": [{"league": {"standings": [[
                {"rank": 1, "team": {"id": 7}, "points": 9}
            ]]}}]},
        )
        old = self.delta()
        newer_data = {"response": [{"league": {"standings": [[
            {"rank": 1, "team": {"id": 7}, "points": 12}
        ]]}}]}
        TournamentStandings.objects.filter(pk=table.pk).update(
            data=newer_data,
            fetched_at=self.now + timedelta(minutes=1),
        )
        import_product_payload(old)
        table.refresh_from_db()
        self.assertEqual(table.data, newer_data)
        self.assertEqual(table.fetched_at, self.now + timedelta(minutes=1))

    def test_manual_old_match_can_be_sent(self):
        self.match.start_timestamp = self.now - timedelta(days=39)
        self.match.save(update_fields=["start_timestamp", "updated_at"])
        self.assertEqual(self.delta()["sections"]["football.Match"]["rows"], [])
        packet = self.delta(explicit=[self.match.pk])
        self.assertEqual(len(packet["sections"]["football.Match"]["rows"]), 1)
