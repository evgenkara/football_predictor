from datetime import datetime, time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    ExternalMatchId,
    ExternalTournamentId,
    Match,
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

from api.v1.views import league_priority


class ProductApiV1Tests(TestCase):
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

    def test_home_accepts_iso_date(self):
        response = self.client.get(
            reverse("api_v1:home"),
            {"date": self.selected_date.isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], self.selected_date.isoformat())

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
