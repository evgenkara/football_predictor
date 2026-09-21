from datetime import datetime, time

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    ExternalMatchId,
    Match,
    Season,
    Team,
    Tournament,
)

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
            raw_data={"api_key": "must-not-leak"},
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
