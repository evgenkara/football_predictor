from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION
from provider_data.product_models import ProviderProductEntity

from api.v1.views import league_priority


class ProductApiV1Tests(TestCase):
    def setUp(self):
        # Existing tests validate full PRO serialization; unauthenticated
        # API redaction remains under separate strict access tests.
        grant = patch(
            'predictions.services.product_entitlements.ProductEntitlementService.for_user',
            return_value=SimpleNamespace(plan='pro'),
        )
        grant.start()
        self.addCleanup(grant.stop)

    @classmethod
    def setUpTestData(cls):
        cls.selected_date = timezone.localdate()
        cls.home_team = Team.objects.create(
            name="Home FC",
            raw_data={"secret": "must-not-leak"},
        )
        cls.away_team = Team.objects.create(name="Away FC")
        cls.tournament = Tournament.objects.create(
            name="Premier League",
            country_code="ENG",
            raw_data={
                "api_key": "must-not-leak",
                "api_football": {"country": "England"},
            },
        )
        ExternalTournamentId.objects.create(
            tournament=cls.tournament,
            provider="api_football",
            external_id="39",
        )
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        kickoff = timezone.make_aware(
            datetime.combine(cls.selected_date, time(hour=15)),
            timezone.get_current_timezone(),
        )
        cls.match = Match.objects.create(
            home_team=cls.home_team,
            away_team=cls.away_team,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=kickoff,
            status="scheduled",
            raw_data={"provider_secret": "must-not-leak"},
        )
        ExternalMatchId.objects.create(
            match=cls.match,
            provider="api_football",
            external_id="123456",
        )

    def make_official_pick(
        self,
        *,
        match=None,
        selection_version,
        selected_at,
        tier=None,
    ):
        match = match or self.match
        generated_at = match.start_timestamp - timedelta(hours=2)
        snapshot, _ = MagicscorePredictionSnapshot.objects.get_or_create(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label="PROSPECTIVE",
            defaults={
                "kickoff": match.start_timestamp,
                "generated_at": generated_at,
                "data_cutoff": generated_at,
                "artifact_fit_cutoff": generated_at - timedelta(days=100),
                "p_home": 0.10,
                "p_draw": 0.15,
                "p_away": 0.75,
                "predicted_outcome": "A",
                "confidence": 0.75,
                "high_confidence": True,
                "hc_threshold": 0.745,
                "ad_p_home": 0.10,
                "ad_p_draw": 0.20,
                "ad_p_away": 0.70,
                "ad_lambda_home": 0.8,
                "ad_lambda_away": 1.8,
                "sos_p_home": 0.15,
                "sos_p_draw": 0.20,
                "sos_p_away": 0.65,
                "sos_lambda_home": 0.9,
                "sos_lambda_away": 1.7,
                "direct_p_home": 0.10,
                "direct_p_draw": 0.15,
                "direct_p_away": 0.75,
                "metadata": {},
            },
        )
        odds, _ = ApiFootballOddsSnapshot.objects.get_or_create(
            match=match,
            snapshot_label="T24",
            defaults={
                "fixture_id": str(match.pk),
                "kickoff": match.start_timestamp,
                "captured_at": generated_at - timedelta(hours=1),
                "hours_to_kickoff": 3.0,
                "available": True,
                "source_updated_at": generated_at - timedelta(hours=1),
                "bookmaker_count": 1,
                "bet_count": 1,
                "raw_data": {},
            },
        )
        metadata = {"signal_tier": tier} if tier else {}
        return OfficialPick.objects.create(
            match=match,
            prediction_snapshot=snapshot,
            odds_snapshot=odds,
            selection_version=selection_version,
            selected_outcome="A",
            model_probability=0.75,
            bookmaker_odds=1.50,
            market_fair_probability=0.60,
            edge=0.15,
            bookmaker_count=1,
            selected_at=selected_at,
            metadata=metadata,
        )

    def test_home_returns_stable_envelope_and_null_prediction(self):
        response = self.client.get(reverse("api_v1:home"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["date"], self.selected_date.isoformat())
        self.assertEqual(len(payload["leagues"]), 1)
        match = payload["leagues"][0]["matches"][0]
        self.assertEqual(match["id"], self.match.pk)
        self.assertEqual(match["fixture_id"], "123456")
        self.assertIsNone(match["prediction"])
        self.assertEqual(payload["leagues"][0]["api_football_id"], 39)
        self.assertIsNone(match["status_minute"])
        self.assertIsNone(match["status_extra"])

    def test_home_uses_saved_live_status_without_match_center_queries(self):
        self.match.status = "live"
        self.match.raw_data = {
            "api_football": {
                "fixture": {"status": {"short": "2H", "elapsed": 67}}
            }
        }
        self.match.save(update_fields=["status", "raw_data"])

        with patch("api.v1.views.build_match_center") as match_center:
            response = self.client.get(reverse("api_v1:home"))

        match_center.assert_not_called()
        match = response.json()["leagues"][0]["matches"][0]
        self.assertEqual(match["status"], "live")
        self.assertEqual(match["status_short"], "2H")
        self.assertEqual(match["status_minute"], 67)
        self.assertIsNone(match["status_extra"])

    def test_home_serializes_ht_and_terminal_status_without_fake_minute(self):
        self.match.status = "live"
        self.match.raw_data = {
            "api_football": {"fixture": {"status": {"short": "HT"}}}
        }
        self.match.save(update_fields=["status", "raw_data"])
        match = self.client.get(reverse("api_v1:home")).json()["leagues"][0]["matches"][0]
        self.assertEqual((match["status_short"], match["status_minute"]), ("HT", None))

        self.match.status = "finished"
        self.match.save(update_fields=["status"])
        match = self.client.get(reverse("api_v1:home")).json()["leagues"][0]["matches"][0]
        self.assertEqual(match["status"], "finished")
        self.assertEqual(match["status_short"], "FT")
        self.assertIsNone(match["status_minute"])

    def test_home_serializes_first_half_and_trusted_added_time(self):
        self.match.status = "live"
        self.match.raw_data = {
            "api_football": {
                "fixture": {"status": {"short": "1H", "elapsed": 45, "extra": 2}}
            }
        }
        self.match.save(update_fields=["status", "raw_data"])

        match = self.client.get(reverse("api_v1:home")).json()["leagues"][0]["matches"][0]

        self.assertEqual(match["status_short"], "1H")
        self.assertEqual(match["status_minute"], 45)
        self.assertEqual(match["status_extra"], 2)

    def test_home_live_without_saved_minute_does_not_invent_clock(self):
        self.match.status = "live"
        self.match.raw_data = {"api_football": {"fixture": {"status": {"short": "LIVE"}}}}
        self.match.save(update_fields=["status", "raw_data"])

        match = self.client.get(reverse("api_v1:home")).json()["leagues"][0]["matches"][0]

        self.assertEqual(match["status_short"], "LIVE")
        self.assertIsNone(match["status_minute"])
        self.assertIsNone(match["status_extra"])

    def test_home_uses_fresh_verified_fixture_raw_status_in_one_prefetch(self):
        self.match.status = "live"
        self.match.raw_data = {"api_football": {"fixture": {"status": {"short": "LIVE"}}}}
        self.match.save(update_fields=["status", "raw_data"])
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="fixture",
            data={"response": [{"fixture": {
                "id": 123456, "status": {"short": "2H", "elapsed": 67},
            }}]},
        )

        response = self.client.get(reverse("api_v1:home"))

        match = response.json()["leagues"][0]["matches"][0]
        self.assertEqual((match["status_short"], match["status_minute"]), ("2H", 67))

    def test_home_rejects_fixture_raw_for_another_provider_fixture(self):
        self.match.status = "live"
        self.match.raw_data = {"api_football": {"fixture": {"status": {"short": "LIVE"}}}}
        self.match.save(update_fields=["status", "raw_data"])
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="fixture",
            data={"response": [{"fixture": {
                "id": 999999, "status": {"short": "1H", "elapsed": 34},
            }}]},
        )

        match = self.client.get(reverse("api_v1:home")).json()["leagues"][0]["matches"][0]
        self.assertEqual(match["status_short"], "LIVE")
        self.assertIsNone(match["status_minute"])

    def test_home_without_params_keeps_existing_contract(self):
        response = self.client.get(reverse("api_v1:home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.json()),
            {"schema_version", "generated_at", "date", "leagues"},
        )
        self.assertEqual(
            response.json()["date"],
            timezone.localdate().isoformat(),
        )

    def test_search_requires_two_characters_and_returns_bounded_public_entities(self):
        response = self.client.get(reverse("api_v1:search"), {"q": "H"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])

        response = self.client.get(reverse("api_v1:search"), {"q": "Home"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["type"], "team")
        self.assertEqual(response.json()["results"][0]["id"], self.home_team.pk)
        self.assertNotIn("raw_data", response.json()["results"][0])

    def test_search_returns_saved_api_football_player_without_provider_call(self):
        ProviderProductEntity.objects.create(
            identity_hash="a" * 64,
            provider_slug="api_football",
            entity_type="player",
            external_id="987",
            source_endpoint="/players/profiles",
            source_pointer="test",
            source_observation_id=1,
            source_receipt_id=1,
            observed_at=timezone.now(),
            raw_sha256="b" * 64,
            data={"player": {"id": 987, "name": "Search Player", "nationality": "UA"}},
        )

        response = self.client.get(reverse("api_v1:search"), {"q": "Search"})

        self.assertEqual(response.status_code, 200)
        player = next(row for row in response.json()["results"] if row["type"] == "player")
        self.assertEqual(player["id"], 987)
        self.assertEqual(player["name"], "Search Player")

    def test_search_resolves_reviewed_team_names_in_both_scripts(self):
        liverpool = Team.objects.create(name="Liverpool", country_code="GB")
        madrid = Team.objects.create(name="Реал Мадрид", country_code="ES")
        for query, expected in (
            ("liverpool", liverpool.pk), ("ливерпуль", liverpool.pk),
            ("Real Madrid", madrid.pk), ("реал мадрид", madrid.pk),
        ):
            with self.subTest(query=query):
                response = self.client.get(reverse("api_v1:search"), {"q": query})
                ids = [row["id"] for row in response.json()["results"] if row["type"] == "team"]
                self.assertIn(expected, ids)

    def test_search_language_controls_team_and_competition_display_names(self):
        liverpool = Team.objects.create(name="Liverpool", country_code="GB")
        for language, team_name, competition_name in (
            ("en", "Liverpool", "Premier League"),
            ("ru", "Ливерпуль", "Премьер-лига"),
            ("uk", "Ліверпуль", "Прем'єр-ліга"),
        ):
            with self.subTest(language=language):
                response = self.client.get(
                    reverse("api_v1:search"), {"q": "Liverpool"},
                    HTTP_ACCEPT_LANGUAGE=language,
                )
                team = next(row for row in response.json()["results"] if row["type"] == "team")
                self.assertEqual(team["id"], liverpool.pk)
                self.assertEqual(team["display_name"], team_name)
                home = self.client.get(reverse("api_v1:home"), HTTP_ACCEPT_LANGUAGE=language).json()
                self.assertEqual(home["leagues"][0]["display_name"], competition_name)

    def test_home_accepts_iso_date(self):
        response = self.client.get(
            reverse("api_v1:home"),
            {"date": self.selected_date.isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], self.selected_date.isoformat())

    def test_home_selects_requested_date(self):
        requested_date = self.selected_date + timedelta(days=2)
        selected_match = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=timezone.make_aware(
                datetime.combine(requested_date, time(hour=12)),
                timezone.get_current_timezone(),
            ),
            status="scheduled",
        )

        response = self.client.get(
            reverse("api_v1:home"),
            {"date": requested_date.isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], requested_date.isoformat())
        self.assertEqual(
            [
                match["id"]
                for league in response.json()["leagues"]
                for match in league["matches"]
            ],
            [selected_match.pk],
        )

    def test_home_timezone_uses_requested_calendar_day_boundary(self):
        requested_date = date(2026, 9, 24)
        inside_early_utc = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=datetime(
                2026, 9, 25, 6, 30, tzinfo=ZoneInfo("UTC")
            ),
            status="scheduled",
        )
        outside_at_next_midnight = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=datetime(
                2026, 9, 25, 7, 0, tzinfo=ZoneInfo("UTC")
            ),
            status="scheduled",
        )

        response = self.client.get(
            reverse("api_v1:home"),
            {
                "date": requested_date.isoformat(),
                "timezone": "America/Los_Angeles",
            },
        )

        self.assertEqual(response.status_code, 200)
        match_ids = [
            match["id"]
            for league in response.json()["leagues"]
            for match in league["matches"]
        ]
        self.assertIn(inside_early_utc.pk, match_ids)
        self.assertNotIn(outside_at_next_midnight.pk, match_ids)

    def test_home_timezone_handles_dst_fall_back_day(self):
        requested_date = date(2026, 11, 1)
        late_local_match = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=datetime(
                2026, 11, 2, 7, 30, tzinfo=ZoneInfo("UTC")
            ),
            status="scheduled",
        )

        response = self.client.get(
            reverse("api_v1:home"),
            {
                "date": requested_date.isoformat(),
                "timezone": "America/Los_Angeles",
            },
        )

        match_ids = [
            match["id"]
            for league in response.json()["leagues"]
            for match in league["matches"]
        ]
        self.assertIn(late_local_match.pk, match_ids)

    def test_invalid_dates_return_json_400(self):
        for endpoint in ("api_v1:home", "api_v1:picks"):
            for invalid_date in ("21-09-2026", "20260921"):
                with self.subTest(
                    endpoint=endpoint,
                    invalid_date=invalid_date,
                ):
                    response = self.client.get(
                        reverse(endpoint),
                        {"date": invalid_date},
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json()["error"]["code"],
                        "invalid_date",
                    )

    def test_home_rejects_invalid_timezone(self):
        response = self.client.get(
            reverse("api_v1:home"),
            {
                "date": self.selected_date.isoformat(),
                "timezone": "Mars/Olympus_Mons",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["error"]["code"],
            "invalid_timezone",
        )

    def test_team_detail_returns_canonical_team_and_match_data(self):
        self.home_team.country_code = "ENG"
        self.home_team.save(update_fields=["country_code"])
        ExternalTeamId.objects.create(
            team=self.home_team,
            provider="api_football",
            external_id="101",
        )
        recent = Match.objects.create(
            home_team=self.away_team,
            away_team=self.home_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=timezone.now() - timedelta(days=2),
            status="finished",
            home_score=0,
            away_score=1,
        )
        upcoming = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=timezone.now() + timedelta(days=2),
            status="scheduled",
        )

        response = self.client.get(
            reverse("api_v1:team-detail", args=(self.home_team.pk,))
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["team"],
            {
                "id": self.home_team.pk,
                "name": "Home FC",
                "display_name": "Home FC",
                "logo": payload["team"]["logo"],
                "country": "ENG",
            },
        )
        self.assertIsNotNone(payload["team"]["logo"])
        self.assertEqual(payload["league"]["id"], self.tournament.pk)
        self.assertIn(
            recent.pk,
            [match["id"] for match in payload["recent_matches"]],
        )
        self.assertIn(
            upcoming.pk,
            [match["id"] for match in payload["upcoming_matches"]],
        )
        self.assertIsNone(payload["standings"])

    def test_team_detail_returns_not_found(self):
        response = self.client.get(
            reverse("api_v1:team-detail", args=(999999,))
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")

    def test_team_detail_returns_verified_registered_squad_and_safe_player_ids(self):
        ExternalTeamId.objects.create(
            team=self.home_team, provider="api_football", external_id="101",
        )
        players = [
            {"id": 7000 + index, "name": f"Player {index}",
             "number": index + 1, "position": "Defender"}
            for index in range(11)
        ]
        self.home_team.raw_data = {"api_football_current_squad": {
            "team_api_id": 101, "captured_at": timezone.now().isoformat(),
            "players": players,
        }}
        self.home_team.save(update_fields=["raw_data"])
        for index, player in enumerate(players):
            ProviderProductEntity.objects.create(
                identity_hash=f"{index + 10:064x}",
                provider_slug="api_football", entity_type="player",
                external_id=str(player["id"]), source_endpoint="/players/squads",
                source_pointer="test", source_observation_id=index + 10,
                source_receipt_id=1, observed_at=timezone.now(),
                raw_sha256=f"{index + 20:064x}", data=player,
            )

        payload = self.client.get(
            reverse("api_v1:team-detail", args=(self.home_team.pk,))
        ).json()

        self.assertEqual(len(payload["squad"]), 11)
        self.assertEqual(payload["squad"][0]["api_player_id"], 7000)
        self.assertEqual(payload["squad"][0]["number"], 1)
        self.assertEqual(payload["squad"][0]["position"], "Defender")

    def test_team_detail_rejects_roster_from_wrong_provider_team(self):
        ExternalTeamId.objects.create(
            team=self.home_team, provider="api_football", external_id="101",
        )
        self.home_team.raw_data = {"api_football_current_squad": {
            "team_api_id": 999, "captured_at": timezone.now().isoformat(),
            "players": [{"id": 8000 + index, "name": f"Wrong {index}"}
                        for index in range(11)],
        }}
        self.home_team.save(update_fields=["raw_data"])

        payload = self.client.get(
            reverse("api_v1:team-detail", args=(self.home_team.pk,))
        ).json()
        self.assertEqual(payload["squad"], [])

    def test_team_detail_match_lists_use_canonical_match_ids(self):
        recent = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=timezone.now() - timedelta(days=3),
            status="finished",
            home_score=2,
            away_score=0,
        )
        ExternalMatchId.objects.create(
            match=recent,
            provider="api_football",
            external_id="987654",
        )

        response = self.client.get(
            reverse("api_v1:team-detail", args=(self.home_team.pk,))
        )

        self.assertEqual(response.status_code, 200)
        serialized = next(
            match
            for match in response.json()["recent_matches"]
            if match["id"] == recent.pk
        )
        self.assertEqual(serialized["id"], recent.pk)
        self.assertEqual(serialized["fixture_id"], "987654")

    def test_league_priority(self):
        ordered = [
            league_priority("Premier League", "England"),
            league_priority("LaLiga", "Spain"),
            league_priority("Serie A", "Italy"),
            league_priority("Bundesliga", "Germany"),
            league_priority("Ligue 1", "France"),
            league_priority("Premier League", "Ukraine"),
        ]
        self.assertEqual(ordered, list(range(6)))
        self.assertGreater(
            league_priority("Other League", "Other"),
            ordered[-1],
        )

    def test_match_detail_returns_product_shape(self):
        response = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["match"]["id"], self.match.pk)
        self.assertIsNone(payload["prediction"])
        self.assertIsNone(payload["official_pick"])
        self.assertEqual(
            set(payload["sections"]),
            {"statistics", "lineups", "events", "h2h", "standings"},
        )

    def test_unknown_match_returns_json_404(self):
        response = self.client.get(
            reverse("api_v1:match-detail", args=(999999,))
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")

    def test_picks_returns_stable_envelope(self):
        response = self.client.get(reverse("api_v1:picks"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["date"], self.selected_date.isoformat())
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["picks"], [])

    def test_picks_canonicalize_versions_and_match_detail_agrees(self):
        selected_at = self.match.start_timestamp - timedelta(hours=3)
        legacy = self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V1,
            selected_at=selected_at + timedelta(minutes=5),
        )
        current = self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=selected_at,
            tier="high_confidence",
        )

        other_match = Match.objects.create(
            home_team=self.home_team,
            away_team=self.away_team,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.match.start_timestamp + timedelta(hours=1),
            status="scheduled",
        )
        other_pick = self.make_official_pick(
            match=other_match,
            selection_version=OfficialPick.SELECTION_VERSION_V1,
            selected_at=selected_at,
        )

        picks_response = self.client.get(reverse("api_v1:picks"))
        self.assertEqual(picks_response.status_code, 200)
        payload = picks_response.json()
        self.assertEqual(payload["count"], 2)
        self.assertEqual(
            [pick["id"] for pick in payload["picks"]],
            [current.pk, other_pick.pk],
        )
        self.assertNotIn(
            legacy.pk,
            [pick["id"] for pick in payload["picks"]],
        )

        detail_response = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(
            detail_response.json()["official_pick"]["id"],
            current.pk,
        )
        self.assertEqual(
            detail_response.json()["official_pick"]["tier"],
            "high_confidence",
        )

    def test_rescheduled_match_hides_stale_prediction_on_api(self):
        self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )
        before = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )
        self.assertEqual(before.status_code, 200)
        self.assertIsNotNone(before.json()["prediction"])
        self.assertIsNotNone(before.json()["official_pick"])

        self.match.start_timestamp += timedelta(minutes=30)
        self.match.save(update_fields=["start_timestamp"])

        detail = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )
        self.assertEqual(detail.status_code, 200)
        self.assertIsNone(detail.json()["prediction"])
        self.assertIsNone(detail.json()["official_pick"])

        picks = self.client.get(reverse("api_v1:picks"))
        self.assertEqual(picks.status_code, 200)
        self.assertEqual(picks.json()["count"], 0)

        homepage = self.client.get(reverse("api_v1:home"))
        league_matches = [
            item
            for league in homepage.json()["leagues"]
            for item in league["matches"]
        ]
        target = next(item for item in league_matches if item["id"] == self.match.pk)
        self.assertIsNone(target["prediction"])

    def test_mismatched_odds_kickoff_cannot_publish_pick(self):
        pick = self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )

        pick.odds_snapshot.kickoff += timedelta(minutes=30)
        pick.odds_snapshot.save(update_fields=["kickoff"])

        detail = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )
        self.assertEqual(detail.status_code, 200)
        self.assertIsNotNone(detail.json()["prediction"])
        self.assertIsNone(detail.json()["official_pick"])

        picks = self.client.get(reverse("api_v1:picks"))
        self.assertEqual(picks.status_code, 200)
        self.assertEqual(picks.json()["count"], 0)

    def test_endpoints_are_get_only(self):
        urls = (
            reverse("api_v1:home"),
            reverse("api_v1:match-detail", args=(self.match.pk,)),
            reverse("api_v1:picks"),
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url).status_code, 405)

    def test_raw_data_and_secrets_are_not_exposed(self):
        for url in (
            reverse("api_v1:home"),
            reverse("api_v1:match-detail", args=(self.match.pk,)),
            reverse("api_v1:picks"),
        ):
            with self.subTest(url=url):
                body = self.client.get(url).content.decode("utf-8")
                self.assertNotIn("raw_data", body)
                self.assertNotIn("must-not-leak", body)
                self.assertNotIn("api_key", body)

    def test_match_detail_localizes_display_fields_and_keeps_canonical_data(self):
        self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )
        expected = {
            "ru": ("Победа гостей", "Англия", "Премьер-лига"),
            "en": ("Away win", "England", "Premier League"),
            "uk": ("Перемога гостей", "Англія", "Прем'єр-ліга"),
        }
        canonical = []

        for language, display in expected.items():
            with self.subTest(language=language):
                response = self.client.get(
                    reverse("api_v1:match-detail", args=(self.match.pk,)),
                    {"lang": language},
                )
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                prediction = payload["prediction"]
                league = payload["match"]["league"]
                official_pick = payload["official_pick"]

                self.assertEqual(prediction["prediction_label"], display[0])
                self.assertEqual(official_pick["selection_label"], display[0])
                self.assertEqual(league["country"], "England")
                self.assertEqual(league["name"], "Premier League")
                self.assertEqual(league["country_name"], display[1])
                self.assertEqual(league["display_name"], display[2])
                self.assertEqual(league["canonical_name"], "Premier League")
                self.assertEqual(league["country_code"], "ENG")
                self.assertEqual(prediction["label"], "2")
                self.assertEqual(official_pick["frozen_odds"], 1.5)
                self.assertIn(b'"frozen_odds":1.5', response.content)
                self.assertNotIn(b'"frozen_odds":1,5', response.content)
                canonical.append(
                    (
                        prediction["outcome"],
                        prediction["probabilities"],
                        official_pick["selection"],
                        official_pick["frozen_odds"],
                        payload["match"]["status"],
                    )
                )

        self.assertEqual(canonical, [canonical[0]] * 3)

    def test_no_language_preserves_canonical_fields(self):
        self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )

        response = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,))
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        league = payload["match"]["league"]
        self.assertEqual(league["name"], "Premier League")
        self.assertEqual(league["country"], "England")
        self.assertEqual(league["display_name"], "Премьер-лига")
        self.assertEqual(league["country_name"], "Англия")
        self.assertEqual(payload["prediction"]["outcome"], "A")
        self.assertEqual(payload["official_pick"]["selection"], "A")
        self.assertEqual(payload["official_pick"]["frozen_odds"], 1.5)
        self.assertIn(b'"frozen_odds":1.5', response.content)

    def test_accept_language_variant_localizes_match_detail(self):
        self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )

        response = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,)),
            HTTP_ACCEPT_LANGUAGE="fr-FR, uk-UA;q=0.9, en;q=0.8",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["prediction"]["prediction_label"],
            "Перемога гостей",
        )

    def test_unsupported_language_safely_falls_back_to_russian(self):
        self.make_official_pick(
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_at=self.match.start_timestamp - timedelta(hours=3),
        )

        response = self.client.get(
            reverse("api_v1:match-detail", args=(self.match.pk,)),
            {"lang": "de-DE"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["prediction"]["prediction_label"],
            "Победа гостей",
        )

    def test_match_list_adds_localized_tournament_display_fields(self):
        response = self.client.get(
            reverse("api_v1:match-list"),
            {"lang": "uk"},
        )

        self.assertEqual(response.status_code, 200)
        tournament = response.json()["results"][0]["tournament"]
        self.assertEqual(tournament["name"], "Premier League")
        self.assertEqual(tournament["country_code"], "ENG")
        self.assertEqual(tournament["display_name"], "Прем'єр-ліга")
        self.assertEqual(tournament["country_name"], "Англія")
