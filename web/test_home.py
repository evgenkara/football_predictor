import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from types import SimpleNamespace
import os
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models import UserFavoriteTeam
from football.models import Match, Season, Team, Tournament
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL


class HomeExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate()
        cls.premier_league = Tournament.objects.create(
            name="Premier League",
            country_code="ENG",
        )
        cls.ordinary_league = Tournament.objects.create(
            name="Regional League",
            country_code="ZZZ",
        )
        cls.premier_season = Season.objects.create(
            tournament=cls.premier_league,
            name="2026/27",
        )
        cls.ordinary_season = Season.objects.create(
            tournament=cls.ordinary_league,
            name="2026",
        )
        cls.favorite_team = Team.objects.create(name="Favorite City")
        cls.away_team = Team.objects.create(name="Away United")
        cls.other_team = Team.objects.create(name="Other Club")

        cls.ordinary_match = cls._make_match(
            tournament=cls.ordinary_league,
            season=cls.ordinary_season,
            home_team=cls.favorite_team,
            away_team=cls.other_team,
            hour=12,
            status="scheduled",
        )
        cls.predicted_match = cls._make_match(
            tournament=cls.premier_league,
            season=cls.premier_season,
            home_team=cls.away_team,
            away_team=cls.other_team,
            hour=14,
            status="scheduled",
        )
        cls.live_match = cls._make_match(
            tournament=cls.premier_league,
            season=cls.premier_season,
            home_team=cls.other_team,
            away_team=cls.favorite_team,
            hour=16,
            status="2H",
            home_score=2,
            away_score=1,
            raw_data={"api_football": {"fixture": {"status": {"elapsed": 67}}}},
        )
        cls.cancelled_match = cls._make_match(
            tournament=cls.premier_league,
            season=cls.premier_season,
            home_team=cls.other_team,
            away_team=cls.away_team,
            hour=18,
            status="CANC",
        )
        prediction = cls._make_prediction(cls.predicted_match)
        odds = ApiFootballOddsSnapshot.objects.create(
            match=cls.predicted_match,
            fixture_id=str(cls.predicted_match.pk),
            snapshot_label="T24",
            kickoff=cls.predicted_match.start_timestamp,
            captured_at=prediction.generated_at - timedelta(hours=1),
            hours_to_kickoff=4,
            available=True,
            source_updated_at=prediction.generated_at - timedelta(hours=1),
            bookmaker_count=3,
            bet_count=1,
        )
        OfficialPick.objects.create(
            match=cls.predicted_match,
            prediction_snapshot=prediction,
            odds_snapshot=odds,
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_outcome="H",
            model_probability=.68,
            bookmaker_odds=1.7,
            market_fair_probability=.60,
            edge=.08,
            bookmaker_count=3,
            selected_at=prediction.generated_at + timedelta(minutes=5),
        )

        user_model = get_user_model()
        cls.user = user_model.objects.create_user(
            username="home-user",
            password="test-password",
        )
        cls.other_user = user_model.objects.create_user(
            username="other-user",
            password="test-password",
        )
        UserFavoriteTeam.objects.create(
            user=cls.user,
            team=cls.favorite_team,
        )
        UserFavoriteTeam.objects.create(
            user=cls.other_user,
            team=cls.other_team,
        )

    def setUp(self):
        # The homepage is now intentionally restricted to selected favorites.
        self.client.cookies["magicscore.favorite_leagues.v1"] = json.dumps([
            self.premier_league.pk, self.ordinary_league.pk,
        ])

    @classmethod
    def _make_match(
        cls,
        *,
        tournament,
        season,
        home_team,
        away_team,
        hour,
        status,
        home_score=None,
        away_score=None,
        raw_data=None,
    ):
        kickoff = timezone.make_aware(
            datetime.combine(cls.day, time(hour=hour)),
            timezone.get_current_timezone(),
        )
        return Match.objects.create(
            tournament=tournament,
            season=season,
            home_team=home_team,
            away_team=away_team,
            start_timestamp=kickoff,
            status=status,
            home_score=home_score,
            away_score=away_score,
            raw_data=raw_data or {},
        )

    @classmethod
    def _make_prediction(cls, match):
        generated_at = match.start_timestamp - timedelta(hours=3)
        return MagicscorePredictionSnapshot.objects.create(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=generated_at - timedelta(days=100),
            p_home=.68,
            p_draw=.19,
            p_away=.13,
            predicted_outcome="H",
            confidence=.68,
            high_confidence=False,
            hc_threshold=.745,
            ad_p_home=.65,
            ad_p_draw=.20,
            ad_p_away=.15,
            ad_lambda_home=1.8,
            ad_lambda_away=.8,
            sos_p_home=.64,
            sos_p_draw=.21,
            sos_p_away=.15,
            sos_lambda_home=1.7,
            sos_lambda_away=.9,
            direct_p_home=.68,
            direct_p_draw=.19,
            direct_p_away=.13,
        )

    @patch(
        'web.views.ProductEntitlementService.for_user',
        return_value=SimpleNamespace(plan='pro'),
    )
    def test_home_renders_grouped_matches_priority_and_prediction_states(self, _pro):
        response = self.client.get(reverse("web:home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["match_groups"][0]["tournament"],
            self.premier_league,
        )
        self.assertContains(response, "Favorite City")
        self.assertContains(response, "Вероятности Magicscore")
        self.assertContains(response, "П1 · 68%")
        self.assertNotContains(response, "MAGICSCORE PICK")
        self.assertNotContains(response, "Проверено Magicscore")
        self.assertNotContains(response, "Official Picks")
        self.assertContains(response, "67′")
        self.assertContains(response, "ОТМЕНЁН")
        self.assertContains(response, "team-logo-fallback")
        self.assertContains(
            response,
            'class="language-switcher language-switcher-v2"',
        )
        self.assertContains(
            response,
            'class="account-state-label">Войти</span>',
        )
        self.assertEqual(
            response.content.count(
                b'class="language-flag-option"'
            ),
            2,
        )
        self.assertEqual(
            response.content.count(
                b"prediction-chip"
            ),
            1,
        )

    def test_configured_sponsor_appears_after_android_card(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_HOME_1_URL": "https://example.com/offer",
            "MAGICSCORE_SPONSOR_HOME_1_IMAGE": "https://example.com/ad.webp",
            "MAGICSCORE_SPONSOR_HOME_1_NAME": "Example Sponsor",
            "MAGICSCORE_SPONSOR_HOME_2_URL": "",
            "MAGICSCORE_SPONSOR_HOME_2_IMAGE": "",
        }):
            response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn('data-sponsor-placement="home"', page)
        self.assertIn('rel="sponsored nofollow noopener noreferrer"', page)
        self.assertLess(
            page.index("p2-android-card"),
            page.index('data-sponsor-placement="home"'),
        )

    def test_date_navigation_and_invalid_date_are_safe(self):
        tomorrow = self.day + timedelta(days=1)
        response = self.client.get(
            reverse("web:home"),
            {"date": tomorrow.isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["selected_date"],
            tomorrow,
        )

        labels = {
            item["date"]: str(item["label"])
            for item
            in response.context[
                "navigation_dates"
            ]
        }

        self.assertEqual(len(response.context["navigation_dates"]), 21)
        self.assertEqual(
            response.context["navigation_dates"][0]["date"],
            self.day - timedelta(days=10),
        )
        self.assertEqual(
            response.context["navigation_dates"][-1]["date"],
            self.day + timedelta(days=10),
        )
        self.assertEqual(
            sum(item["is_today"] for item in response.context["navigation_dates"]),
            1,
        )
        self.assertContains(response, 'data-p2-calendar')
        self.assertContains(response, 'data-p2-date-track')
        self.assertContains(response, 'data-p2-date-step="-1"')
        self.assertContains(response, 'data-p2-date-step="1"')

        self.assertEqual(
            labels[self.day],
            (
                "Пн",
                "Вт",
                "Ср",
                "Чт",
                "Пт",
                "Сб",
                "Вс",
            )[self.day.weekday()],
        )
        today_item = next(
            item
            for item in response.context["navigation_dates"]
            if item["date"] == self.day
        )
        self.assertEqual(str(today_item["today_label"]), "Сегодня")

        self.assertEqual(
            labels[tomorrow],
            (
                "Пн",
                "Вт",
                "Ср",
                "Чт",
                "Пт",
                "Сб",
                "Вс",
            )[tomorrow.weekday()],
        )

        self.assertNotIn(
            "Вчера",
            labels.values(),
        )

        self.assertNotIn(
            "Завтра",
            labels.values(),
        )

        self.assertContains(
            response,
            'aria-current="date"',
        )

        invalid = self.client.get(reverse("web:home"), {"date": "not-a-date"})
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context["selected_date"], self.day)

    def test_home_filters_by_selected_timezone_day_boundary(self):
        requested_date = date(2026, 9, 24)
        inside = Match.objects.create(
            tournament=self.premier_league,
            season=self.premier_season,
            home_team=self.favorite_team,
            away_team=self.away_team,
            start_timestamp=datetime(
                2026, 9, 25, 6, 30, tzinfo=ZoneInfo("UTC")
            ),
            status="scheduled",
        )
        outside = Match.objects.create(
            tournament=self.premier_league,
            season=self.premier_season,
            home_team=self.favorite_team,
            away_team=self.away_team,
            start_timestamp=datetime(
                2026, 9, 25, 7, 0, tzinfo=ZoneInfo("UTC")
            ),
            status="scheduled",
        )

        response = self.client.get(
            reverse("web:home"),
            {
                "date": requested_date.isoformat(),
                "timezone": "America/Los_Angeles",
            },
        )

        match_ids = {match.pk for match in response.context["matches"]}
        self.assertIn(inside.pk, match_ids)
        self.assertNotIn(outside.pk, match_ids)
        self.assertEqual(response.context["selected_timezone"], "America/Los_Angeles")
        self.assertContains(response, "timezone=America/Los_Angeles")

    def test_authenticated_favorite_is_marked_without_leaking_other_user(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:home"))

        self.assertTrue(response.context["favorite_team_ids"] == {self.favorite_team.pk})
        self.assertContains(response, 'class="team-favorite"', count=2)
        ordinary_group = next(
            group
            for group in response.context["match_groups"]
            if group["tournament"] == self.ordinary_league
        )
        self.assertTrue(ordinary_group["has_user_favorite"])
        rendered_matches = [
            match
            for group in response.context["match_groups"]
            for match in group["matches"]
        ]
        self.assertTrue(
            all(
                not match.web_home_is_favorite
                for match in rendered_matches
                if match.home_team_id == self.other_team.pk
            )
        )
        self.assertTrue(
            all(
                not match.web_away_is_favorite
                for match in rendered_matches
                if match.away_team_id == self.other_team.pk
            )
        )

    def test_anonymous_home_has_no_favorite_state(self):
        response = self.client.get(reverse("web:home"))

        self.assertEqual(response.context["favorite_team_ids"], set())
        self.assertNotContains(response, "Избранная команда")

    def test_large_fixture_day_hydrates_only_bounded_favorites(self):
        from web.views import _attach_media

        bulk = [
            Match(
                tournament=self.ordinary_league,
                season=self.ordinary_season,
                home_team=self.favorite_team,
                away_team=self.other_team,
                start_timestamp=self.ordinary_match.start_timestamp,
                status="scheduled",
            )
            for _ in range(240)
        ]
        Match.objects.bulk_create(bulk)

        with patch("web.views._attach_media", wraps=_attach_media) as media:
            first = self.client.get(reverse("web:home"))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.context["counts"]["all"], 244)
        self.assertEqual(first.context["home_pagination"]["total_pages"], 1)
        self.assertEqual(first.content.count(b"p2-match-card state-"), 240)
        self.assertEqual(first.context["omitted_match_count"], 4)
        self.assertEqual(media.call_count, 2)
        self.assertEqual(len(media.call_args_list[0].args[0]), 0)
        self.assertEqual(len(media.call_args_list[1].args[0]), 240)
        self.assertNotContains(first, 'class="p2-page-nav"')

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(plan="pro"),
    )
    def test_full_day_prediction_counter_survives_favorite_filter(self, _pro):
        result = self.client.get(reverse("web:home"))
        self.assertEqual(result.context["counts"]["all"], 4)
        self.assertEqual(result.context["counts"]["predictions"], 1)
        self.assertEqual(result.context["home_pagination"]["total_pages"], 1)

    def test_legacy_pagination_and_tournament_links_redirect(self):
        root = reverse("web:home")
        old_page = self.client.get(root, {"page": "2"})
        self.assertEqual(old_page.status_code, 301)
        self.assertEqual(old_page.url, root)
        filtered = self.client.get(root, {"tournament": str(self.ordinary_league.pk)})
        detail_url = reverse("web:tournament-detail", args=[self.ordinary_league.pk])
        self.assertEqual(filtered.status_code, 301)
        self.assertEqual(filtered.url, detail_url)
        detail = self.client.get(detail_url)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["selected_tournament_obj"], self.ordinary_league)
        self.assertEqual(
            [match.pk for group in detail.context["match_groups"]
             for match in group["matches"]],
            [self.ordinary_match.pk],
        )
        self.assertContains(detail, f'https://magicscore.pro{detail_url}')

    def test_invalid_tournament_query_is_404(self):
        for value in ("abc", "0", "-5"):
            self.assertEqual(
                self.client.get(reverse("web:home"), {"tournament": value}).status_code,
                404,
            )

    def test_only_favorites_are_hydrated_and_empty_selection_is_valid(self):
        self.client.cookies["magicscore.favorite_leagues.v1"] = json.dumps([
            self.premier_league.pk,
        ])
        favorite = self.client.get(reverse("web:home"))
        self.assertEqual(favorite.status_code, 200)
        rendered = [m.pk for g in favorite.context["match_groups"] for m in g["matches"]]
        self.assertNotIn(self.ordinary_match.pk, rendered)
        self.assertIn(self.predicted_match.pk, rendered)
        self.assertEqual(favorite.context["counts"]["all"], 4)

        self.client.cookies["magicscore.favorite_leagues.v1"] = "[]"
        empty = self.client.get(reverse("web:home"))
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.context["match_groups"], [])
        self.assertContains(empty, "Пока нет избранных турниров")
        self.assertEqual(empty.context["counts"]["all"], 4)
