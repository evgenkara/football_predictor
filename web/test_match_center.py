from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
import os

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models import UserFavoriteTeam
from football.models import (
    ExternalTeamId,
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
    TournamentStandings,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL


class MatchCenterExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(
            name="Premier League",
            country_code="ENG",
        )
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.home_team = Team.objects.create(name="North London FC")
        cls.away_team = Team.objects.create(name="West London United")
        cls.other_team = Team.objects.create(name="Unrelated City")
        ExternalTeamId.objects.create(
            team=cls.home_team,
            provider="api_football",
            external_id="101",
        )
        ExternalTeamId.objects.create(
            team=cls.away_team,
            provider="api_football",
            external_id="202",
        )

        kickoff = timezone.now() + timedelta(hours=2)
        cls.match = Match.objects.create(
            home_team=cls.home_team,
            away_team=cls.away_team,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=kickoff,
            status="scheduled",
        )
        cls.live_match = Match.objects.create(
            home_team=cls.home_team,
            away_team=cls.away_team,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=timezone.now() - timedelta(hours=1),
            status="live",
            home_score=2,
            away_score=1,
        )
        cls.finished_match = Match.objects.create(
            home_team=cls.away_team,
            away_team=cls.home_team,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=timezone.now() - timedelta(days=20),
            status="finished",
            home_score=1,
            away_score=1,
        )
        cls.cancelled_match = Match.objects.create(
            home_team=cls.home_team,
            away_team=cls.other_team,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=timezone.now() + timedelta(days=1),
            status="cancelled",
        )

        cls.prediction = cls._make_prediction(cls.match)
        cls.odds = ApiFootballOddsSnapshot.objects.create(
            match=cls.match,
            fixture_id=str(cls.match.pk),
            snapshot_label="T24",
            kickoff=cls.match.start_timestamp,
            captured_at=cls.prediction.generated_at - timedelta(hours=1),
            hours_to_kickoff=4,
            available=True,
            source_updated_at=cls.prediction.generated_at - timedelta(hours=1),
            bookmaker_count=4,
            bet_count=1,
        )
        cls.legacy_pick = cls._make_pick(
            OfficialPick.SELECTION_VERSION_V1,
            selected_at=cls.prediction.generated_at + timedelta(minutes=10),
            odds=1.61,
        )
        cls.current_pick = cls._make_pick(
            OfficialPick.SELECTION_VERSION_V2,
            selected_at=cls.prediction.generated_at + timedelta(minutes=5),
            odds=1.67,
        )

        cls._make_match_center_data()
        cls._make_standings()

        user_model = get_user_model()
        cls.user = user_model.objects.create_user(username="match-user")
        cls.other_user = user_model.objects.create_user(username="other-user")
        UserFavoriteTeam.objects.create(user=cls.user, team=cls.home_team)
        UserFavoriteTeam.objects.create(user=cls.other_user, team=cls.away_team)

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
            high_confidence=True,
            hc_threshold=.64,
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

    @classmethod
    def _make_pick(cls, version, *, selected_at, odds):
        return OfficialPick.objects.create(
            match=cls.match,
            prediction_snapshot=cls.prediction,
            odds_snapshot=cls.odds,
            selection_version=version,
            selected_outcome="H",
            model_probability=.68,
            bookmaker_odds=odds,
            market_fair_probability=.59,
            edge=.09,
            bookmaker_count=4,
            selected_at=selected_at,
        )

    @classmethod
    def _raw(cls, data_type, response):
        RawMatchData.objects.create(
            match=cls.live_match,
            provider="api_football",
            data_type=data_type,
            data={"response": response},
        )

    @classmethod
    def _make_match_center_data(cls):
        cls._raw("fixture", [{
            "fixture": {
                "status": {"short": "2H", "long": "Second Half", "elapsed": 67},
                "venue": {"name": "Magicscore Arena"},
                "referee": "A. Referee",
            }
        }])
        cls._raw("event", [
            {
                "time": {"elapsed": 51},
                "team": {"id": 101, "name": cls.home_team.name},
                "player": {"name": "Alex Forward"},
                "assist": {"name": "Sam Creator"},
                "type": "Goal",
                "detail": "Normal Goal",
                "comments": "2-1",
            },
            {
                "time": {"elapsed": 63},
                "team": {"id": 101, "name": cls.home_team.name},
                "player": {"name": "Home Keeper"},
                "assist": {"name": "Home Substitute"},
                "type": "subst",
                "detail": "Substitution 1",
            },
        ])
        cls._raw("statistics", [
            {"team": {"id": 101, "name": cls.home_team.name}, "statistics": [
                {"type": "Ball Possession", "value": "58%"},
                {"type": "Total Shots", "value": 12},
            ]},
            {"team": {"id": 202, "name": cls.away_team.name}, "statistics": [
                {"type": "Ball Possession", "value": "42%"},
                {"type": "Total Shots", "value": 8},
            ]},
        ])
        cls._raw("lineups", [
            {
                "team": {"id": 101, "name": cls.home_team.name},
                "formation": "4-3-3",
                "coach": {"name": "H. Coach"},
                "startXI": [{"player": {"id": 1, "name": "Home Keeper", "number": 1, "pos": "G", "grid": "1:1"}}],
                "substitutes": [{"player": {"id": 3, "name": "Home Substitute", "number": 12, "pos": "G"}}],
            },
            {
                "team": {"id": 202, "name": cls.away_team.name},
                "formation": "4-2-3-1",
                "coach": {"name": "A. Coach"},
                "startXI": [{"player": {"id": 2, "name": "Away Keeper", "number": 1, "pos": "G", "grid": "1:1"}}],
                "substitutes": [],
            },
        ])
        cls._raw("players", [
            {
                "team": {"id": 101, "name": cls.home_team.name},
                "players": [{
                    "player": {
                        "id": 1,
                        "name": "Home Keeper",
                        "photo": "https://media.api-sports.io/football/players/1.png",
                    },
                    "statistics": [{"games": {"number": 1, "position": "G"}}],
                }],
            },
            {
                "team": {"id": 202, "name": cls.away_team.name},
                "players": [{
                    "player": {
                        "id": 2,
                        "name": "Away Keeper",
                        "photo": "https://media.api-sports.io/football/players/2.png",
                    },
                    "statistics": [{"games": {"number": 1, "position": "G"}}],
                }],
            },
        ])

    @classmethod
    def _make_standings(cls):
        def row(rank, team_id, name, points):
            return {
                "rank": rank,
                "team": {"id": team_id, "name": name, "logo": None},
                "points": points,
                "goalsDiff": rank,
                "all": {"played": 6, "win": 3, "draw": 2, "lose": 1, "goals": {"for": 10, "against": 6}},
                "form": "WWDLW",
                "group": "Premier League",
            }

        TournamentStandings.objects.create(
            tournament=cls.tournament,
            season=cls.season,
            provider="api_football",
            league_external_id="39",
            season_external_id="2026",
            fetched_at=timezone.now(),
            data={"response": [{"league": {"name": "Premier League", "standings": [[
                row(1, 101, cls.home_team.name, 14),
                row(2, 202, cls.away_team.name, 12),
            ]]}}]},
        )

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        ),
    )
    def test_scheduled_match_prediction_and_canonical_official_pick_render(self, _pro_entitlement):
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["official_pick"], self.current_pick)
        self.assertContains(response, "Прогноз матча")
        self.assertContains(response, "П1")
        self.assertContains(response, "68%")
        self.assertNotContains(response, "MAGICSCORE PICK")
        self.assertNotContains(response, "1.67")
        self.assertContains(response, "НАИБОЛЕЕ ВЕРОЯТНЫЙ ИСХОД")

        # Design Reference Pass 2 contract.
        self.assertContains(
            response,
            'data-kickoff-countdown',
        )
        self.assertContains(
            response,
            'data-prekickoff-status-hidden',
        )
        self.assertContains(
            response,
            'class="mc2-intelligence mc2-intelligence-v2',
        )
        self.assertContains(
            response,
            'class="mspro-forecast-pick"',
        )
        self.assertContains(
            response,
            'class="mspro-forecast-options"',
        )
        self.assertContains(
            response,
            'class="mspro-ring"',
        )
        self.assertContains(
            response,
            'class="site-footer"',
        )
        self.assertContains(
            response,
            'href="/policy/"',
        )
        self.assertContains(
            response,
            'href="/privacy/"',
        )
        self.assertContains(
            response,
            'href="/cookies/"',
        )
        self.assertContains(
            response,
            'href="/terms/"',
        )

        self.assertNotContains(
            response,
            ">ДО НАЧАЛА<",
        )

        self.assertNotContains(response, MODEL_VERSION)
        self.assertNotContains(response, "EDGE")

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        ),
    )
    def test_rescheduled_match_does_not_display_old_probabilities(self, _pro_entitlement):
        self.match.start_timestamp += timedelta(minutes=30)
        self.match.save(update_fields=["start_timestamp"])

        response = self.client.get(
            reverse("web:match-detail", args=(self.match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["prediction"])
        self.assertIsNone(response.context["official_pick"])
        self.assertContains(response, "Прогноз пока недоступен")
        self.assertNotContains(response, 'mc2-reference-choice-probability')

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        ),
    )
    def test_upcoming_match_has_lazy_read_only_market_comparison(self, _pro_entitlement):
        from unittest.mock import patch

        with patch("api.v1.probability_profile.predict_snapshot") as calculator:
            response = self.client.get(
                reverse("web:match-detail", args=(self.match.pk,))
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-probability-profile')
        self.assertContains(
            response,
            reverse("api_v1:probability-profile", args=(self.match.pk,)),
        )
        self.assertContains(response, "Сравнить вероятности с рынком")
        self.assertContains(response, "Букмекерский рынок")
        calculator.assert_not_called()

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        ),
    )
    def test_sponsor_after_analysis_preserves_market_comparison(self, _pro_entitlement):
        with patch.dict(os.environ, {
            "MAGICSCORE_SPONSOR_MATCH_1_URL": "https://example.com/match",
            "MAGICSCORE_SPONSOR_MATCH_1_IMAGE": "https://example.com/match.webp",
            "MAGICSCORE_SPONSOR_MATCH_1_NAME": "Example Partner",
        }):
            response = self.client.get(
                reverse("web:match-detail", args=(self.match.pk,))
            )
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn('data-sponsor-placement="match"', page)
        self.assertIn("data-probability-profile", page)
        self.assertLess(
            page.index('data-probability-profile'),
            page.index('data-sponsor-placement="match"'),
        )

    def test_finished_match_omits_market_comparison(self):
        response = self.client.get(
            reverse("web:match-detail", args=(self.finished_match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-probability-profile')

    @patch(
        "web.views.ProductEntitlementService.for_user",
        return_value=SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        ),
    )
    def test_match_analysis_narrative_is_rendered_cutoff_safe(self, _pro_entitlement):
        response = self.client.get(
            reverse(
                "web:match-detail",
                args=(self.match.pk,),
            )
        )

        self.assertEqual(response.status_code, 200)

        narrative = response.context[
            "analysis_narrative"
        ]

        self.assertTrue(
            narrative["deterministic"]
        )
        self.assertTrue(
            narrative["title"]
        )
        self.assertTrue(
            narrative["summary"]
        )

        analysis_as_of = datetime.fromisoformat(
            narrative["analysis_as_of"]
        )

        self.assertLess(
            analysis_as_of,
            self.match.start_timestamp,
        )

        self.assertContains(
            response,
            "РАЗБОР МАТЧА",
        )
        self.assertContains(
            response,
            'class="mc2-analysis mc2-analysis-v3 mspro-narrative" data-pro-narrative',
        )
        self.assertContains(
            response,
            'class="mc2-analysis-summary"',
        )
        # Assert one joined PRO surface, with bookmaker profile remaining lazy.
        rendered = response.content.decode()
        self.assertLess(
            rendered.index('data-pro-premium-dashboard'),
            rendered.index('data-pro-narrative'),
        )
        self.assertLess(
            rendered.index('data-pro-narrative'),
            rendered.index('data-probability-profile'),
        )
        self.assertEqual(rendered.count('data-pro-narrative'), 1)
        self.assertContains(
            response,
            'data-analysis-section="model_view"',
        )
        self.assertContains(
            response,
            'class="mc2-analysis-editorial-card',
        )
        self.assertContains(
            response,
            "🔮",
        )
        self.assertNotContains(
            response,
            "mc2-analysis-card-icon",
        )
        self.assertNotContains(
            response,
            "mc2-analysis-confidence",
        )
        self.assertContains(
            response,
            narrative["title"],
        )
        self.assertContains(
            response,
            narrative["summary"],
        )

        for section in narrative["sections"]:
            self.assertEqual(
                set(section),
                {
                    "type",
                    "title",
                    "text",
                },
            )
            if section["type"] == "official_pick":
                self.assertNotContains(
                    response,
                    'data-analysis-section="official_pick"',
                )
                continue
            self.assertContains(
                response,
                section["title"],
            )
            self.assertContains(
                response,
                section["text"],
            )

        self.assertNotContains(
            response,
            "source_warnings",
        )
        self.assertNotContains(
            response,
            "official_pick_missing",
        )

    def test_live_match_renders_score_status_events_statistics_and_lineups(self):
        response = self.client.get(reverse("web:match-detail", args=(self.live_match.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-label="Счёт 2 : 1"')
        self.assertContains(response, "LIVE · 67′")
        self.assertContains(response, "Alex Forward")
        self.assertContains(response, "Владение")
        self.assertContains(response, "Home Keeper")
        self.assertContains(response, "Magicscore Arena")
        self.assertContains(response, 'class="mc2-lineups"')
        self.assertContains(response, 'class="mc2-lineup"', count=2)
        self.assertContains(response, 'class="mc2-shared-pitch"', count=1)
        self.assertContains(response, 'class="mc2-pitch-player is-home"', count=1)
        self.assertContains(response, 'class="mc2-pitch-player is-away"', count=1)
        self.assertContains(response, "--pitch-x: 26.0%")
        self.assertContains(response, "/football/players/1.png")
        self.assertContains(response, "4-3-3")
        self.assertContains(response, "4-2-3-1")
        self.assertContains(response, "Home Substitute")
        self.assertContains(response, "63′")

        home_lineup = response.context["match_center"]["home_lineup"]
        self.assertEqual(home_lineup["start"][0]["number"], 1)
        self.assertEqual(home_lineup["start"][0]["pos"], "G")
        self.assertEqual(home_lineup["pitch_players"][0]["pitch_x"], 50.0)
        self.assertEqual(home_lineup["substitutions"][0]["player_in"], "Home Substitute")

    def test_live_state_returns_real_statistics_for_browser_polling(self):
        response = self.client.get(
            reverse("web:match-live-state", args=(self.live_match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["is_live"])
        self.assertTrue(data["has_statistics"])
        self.assertTrue(data["has_lineups"])
        self.assertTrue(data["has_home_lineup"])
        self.assertTrue(data["has_away_lineup"])
        stats = {item["key"]: item for item in data["statistics"]}
        self.assertEqual(stats["Ball Possession"]["home"], "58%")
        self.assertEqual(stats["Ball Possession"]["away"], "42%")
        self.assertEqual(stats["Total Shots"]["home"], 12)
        self.assertEqual(stats["Total Shots"]["away"], 8)
        self.assertEqual(stats["Ball Possession"]["home_share"], 58.0)
        self.assertIsNotNone(data["last_updated"])

    def test_live_state_missing_statistics_remains_unavailable_not_zero(self):
        response = self.client.get(
            reverse("web:match-live-state", args=(self.cancelled_match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["has_statistics"])
        self.assertFalse(data["has_lineups"])
        self.assertFalse(data["has_home_lineup"])
        self.assertFalse(data["has_away_lineup"])
        self.assertEqual(data["statistics"], [])
        self.assertFalse(data["is_live"])
        self.assertTrue(data["terminal"])

    def test_live_lineup_first_arrival_is_signalled_by_poll(self):
        qs = RawMatchData.objects.filter(
            match=self.live_match, provider="api_football",
            data_type="lineups",
        )
        raw = qs.first()
        self.assertIsNotNone(raw)
        saved = raw.data
        raw.data = {"response": []}
        raw.save(update_fields=["data"])
        url = reverse("web:match-live-state", args=(self.live_match.pk,))
        before = self.client.get(url).json()
        self.assertFalse(before["has_lineups"])
        self.assertFalse(before["has_home_lineup"])
        self.assertFalse(before["has_away_lineup"])
        raw.data = saved
        raw.save(update_fields=["data"])
        after = self.client.get(url).json()
        self.assertTrue(after["has_lineups"])
        self.assertTrue(after["has_home_lineup"])
        self.assertTrue(after["has_away_lineup"])

    def test_complete_goals_have_verified_running_score_and_periods(self):
        RawMatchData.objects.filter(
            match=self.live_match,
            provider="api_football",
            data_type="event",
        ).delete()
        self._raw("event", [
            {"time": {"elapsed": 12}, "team": {"id": 101},
             "player": {"name": "First Striker"}, "type": "Goal",
             "detail": "Normal Goal"},
            {"time": {"elapsed": 51}, "team": {"id": 101},
             "player": {"name": "Second Striker"}, "type": "Goal",
             "detail": "Normal Goal"},
            {"time": {"elapsed": 70}, "team": {"id": 202},
             "player": {"name": "Away Striker"}, "type": "Goal",
             "detail": "Normal Goal"},
        ])
        response = self.client.get(
            reverse("web:match-live-state", args=(self.live_match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        events = response.json()["events"]
        self.assertEqual([item["minute"] for item in events], [
            "12′", "51′", "70′",
        ])
        self.assertEqual([item.get("goal_score") for item in events], [
            "1:0", "2:0", "2:1",
        ])
        self.assertTrue(events[0]["period_header"])
        self.assertTrue(events[1]["period_header"])
        self.assertNotIn("period_header", events[2])
        self.assertEqual(events[0]["period_score"], "1:0")
        self.assertEqual(events[1]["period_score"], "1:1")

        page = self.client.get(
            reverse("web:match-detail", args=(self.live_match.pk,))
        )
        self.assertContains(page, "mc2-period-break")
        self.assertContains(page, "mc2-event-score")
        self.assertContains(page, "2:1")

    def test_incomplete_goal_events_do_not_invent_score_progression(self):
        response = self.client.get(
            reverse("web:match-live-state", args=(self.live_match.pk,))
        )
        self.assertEqual(response.status_code, 200)
        events = response.json()["events"]
        self.assertTrue(events)
        self.assertTrue(all("goal_score" not in item for item in events))
        self.assertTrue(all("period_score" not in item for item in events))

    def test_team_lineups_tab_uses_stored_match_squad_and_photos(self):
        response = self.client.get(
            reverse(
                "web:team-detail",
                kwargs={
                    "team_id": self.home_team.pk,
                    "slug": "north-london-fc",
                },
            ),
            {"tab": "lineups"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "lineups")
        self.assertTrue(response.context["squad_available"])
        self.assertContains(response, "Home Keeper")
        self.assertContains(response, "/football/players/1.png")
        self.assertContains(response, 'class="team-squad-grid"')

    def test_finished_and_cancelled_states_render_safely(self):
        finished = self.client.get(reverse("web:match-detail", args=(self.finished_match.pk,)))
        cancelled = self.client.get(reverse("web:match-detail", args=(self.cancelled_match.pk,)))
        self.assertEqual(finished.status_code, 200)
        self.assertContains(finished, "ЗАВЕРШЁН")
        self.assertContains(finished, 'aria-label="Счёт 1 : 1"')
        self.assertEqual(cancelled.status_code, 200)
        self.assertContains(cancelled, "ОТМЕНЁН")
        self.assertContains(cancelled, "is-cancelled")

    def test_no_prediction_statistics_or_lineups_use_compact_empty_states(self):
        response = self.client.get(reverse("web:match-detail", args=(self.cancelled_match.pk,)))
        self.assertContains(response, "Прогноз пока недоступен")
        self.assertContains(response, "Статистика недоступна")
        self.assertContains(response, "Составы пока недоступны")

    def test_recent_five_form_shows_both_clubs_without_head_to_head(self):
        # Recent form must work even for opponents who never met.
        target = Match.objects.create(
            tournament=self.tournament, season=self.season,
            home_team=self.home_team, away_team=self.other_team,
            start_timestamp=timezone.now() + timedelta(days=2),
            status="scheduled",
        )
        third = Team.objects.create(name="Form Opponent")
        for n in range(6):
            Match.objects.create(
                tournament=self.tournament, season=self.season,
                home_team=self.home_team, away_team=third,
                start_timestamp=timezone.now() - timedelta(days=n+1),
                status="finished", home_score=2, away_score=0,
            )
            Match.objects.create(
                tournament=self.tournament, season=self.season,
                home_team=self.other_team, away_team=third,
                start_timestamp=timezone.now() - timedelta(days=n+1),
                status="finished", home_score=0, away_score=1,
            )
        response = self.client.get(reverse("web:match-detail", args=(target.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Форма команд и очные встречи")
        self.assertContains(response, "Последние 5 матчей", count=2)
        form = response.context["match_center"]
        self.assertEqual(len(form["home_recent_form"]), 5)
        self.assertEqual(len(form["away_recent_form"]), 5)
        self.assertTrue(all(x["result"] == "W" for x in form["home_recent_form"]))
        self.assertTrue(all(x["result"] == "L" for x in form["away_recent_form"]))

    def test_draw_form_is_rendered_with_distinct_status(self):
        draw = Match.objects.create(
            tournament=self.tournament, season=self.season,
            home_team=self.home_team, away_team=self.other_team,
            start_timestamp=timezone.now() - timedelta(days=1),
            status="finished", home_score=1, away_score=1,
        )
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertEqual(response.status_code, 200)
        form = response.context["match_center"]["home_recent_form"]
        self.assertEqual(form[0]["match"].pk, draw.pk)
        self.assertEqual(form[0]["result"], "D")
        self.assertContains(response, "mc2-recent-form-result is-D")

    def test_recent_form_excludes_future_and_current_fixture(self):
        fake_late = Match.objects.create(
            tournament=self.tournament, season=self.season,
            home_team=self.home_team, away_team=self.other_team,
            start_timestamp=self.match.start_timestamp + timedelta(days=1),
            status="finished", home_score=9, away_score=0,
        )
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertEqual(response.status_code, 200)
        ids = [x["match"].pk for x in response.context["match_center"]["home_recent_form"]]
        self.assertNotIn(self.match.pk, ids)
        self.assertNotIn(fake_late.pk, ids)

    def test_h2h_and_standings_render_and_current_teams_are_emphasized(self):
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertContains(response, "Последние H2H")
        self.assertContains(response, "1 : 1")
        self.assertContains(response, "Таблица")
        self.assertContains(response, 'class="is-match-team"', count=2)

    def test_missing_provider_standings_fall_back_to_canonical_results(self):
        league = Tournament.objects.create(
            name="Fallback League",
            raw_data={"api_football": {"standings": True}},
        )
        season = Season.objects.create(tournament=league, name="2026")
        third = Team.objects.create(name="Fallback Athletic")
        base = timezone.now() - timedelta(days=4)
        for index, (home, away, home_score, away_score) in enumerate((
            (self.home_team, self.away_team, 2, 0),
            (third, self.home_team, 1, 1),
            (self.away_team, third, 3, 1),
        )):
            Match.objects.create(
                home_team=home,
                away_team=away,
                tournament=league,
                season=season,
                start_timestamp=base + timedelta(days=index),
                status="finished",
                home_score=home_score,
                away_score=away_score,
                raw_data={"api_football": {"league": {"round": f"Regular Season - {index + 1}"}}},
            )
        current = Match.objects.create(
            home_team=self.home_team,
            away_team=third,
            tournament=league,
            season=season,
            start_timestamp=timezone.now() + timedelta(days=2),
            status="scheduled",
            raw_data={"api_football": {"league": {"round": "Regular Season - 4"}}},
        )

        response = self.client.get(reverse("web:match-detail", args=(current.pk,)))
        standings = response.context["match_center"]["standings"]

        self.assertTrue(standings["available"])
        self.assertEqual(standings["source"], "canonical_results")
        self.assertEqual(len(standings["rows"]), 3)
        self.assertContains(response, "По сыгранным матчам")

    def test_cup_match_renders_real_rounds_as_knockout_bracket(self):
        cup = Tournament.objects.create(
            name="Test Cup",
            raw_data={"api_football": {"standings": False}},
        )
        season = Season.objects.create(tournament=cup, name="2026")
        third = Team.objects.create(name="Cup Athletic")
        fourth = Team.objects.create(name="Cup Rovers")

        def cup_match(home, away, day, round_name, home_score=None, away_score=None):
            return Match.objects.create(
                home_team=home,
                away_team=away,
                tournament=cup,
                season=season,
                start_timestamp=timezone.now() + timedelta(days=day),
                status="finished" if home_score is not None else "scheduled",
                home_score=home_score,
                away_score=away_score,
                raw_data={"api_football": {"league": {"round": round_name}}},
            )

        cup_match(self.home_team, self.away_team, -6, "Semi-finals", 2, 1)
        cup_match(self.away_team, self.home_team, -2, "Semi-finals", 1, 1)
        cup_match(third, fourth, -3, "Semi-finals", 1, 0)
        current = cup_match(self.home_team, third, 3, "Final")

        response = self.client.get(reverse("web:match-detail", args=(current.pk,)))
        bracket = response.context["match_center"]["bracket"]

        self.assertTrue(bracket["available"])
        self.assertEqual([row["name"] for row in bracket["rounds"]], ["Semi-finals", "Final"])
        self.assertEqual(bracket["rounds"][0]["pairings"][0]["home_score"], 3)
        self.assertContains(response, "Турнирная сетка")
        self.assertContains(response, 'class="mc2-bracket"')
        self.assertNotContains(response, "Таблица недоступна")

    def test_missing_logos_render_initial_fallbacks(self):
        response = self.client.get(reverse("web:match-detail", args=(self.cancelled_match.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "mc2-team-logo", count=2)
        self.assertContains(response, ">U</span>", count=1)

    def test_sections_are_single_server_rendered_blocks_for_mobile_and_desktop(self):
        response = self.client.get(reverse("web:match-detail", args=(self.live_match.pk,)))
        body = response.content.decode()
        for section_id in ("overview", "statistics", "lineups", "h2h", "standings"):
            self.assertEqual(body.count(f'id="{section_id}"'), 1)
        self.assertNotIn("data-mc-tab", body)

    def test_favorite_state_is_scoped_to_authenticated_user(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertTrue(response.context["home_is_favorite"])
        self.assertFalse(response.context["away_is_favorite"])
        self.assertContains(response, 'aria-label="Любимая команда"', count=1)

        self.client.force_login(self.other_user)
        other_response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertFalse(other_response.context["home_is_favorite"])
        self.assertTrue(other_response.context["away_is_favorite"])
        self.assertContains(other_response, 'aria-label="Любимая команда"', count=1)

    def test_back_link_preserves_application_local_match_date(self):
        response = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        expected = timezone.localtime(self.match.start_timestamp).date().isoformat()
        self.assertContains(response, f'name="date" value="{expected}"')
        self.assertNotContains(response, f'href="/?date={expected}"')
        self.assertContains(response, reverse(
            "web:tournament-detail", args=[self.match.tournament_id],
        ))

class PrematchLiveCollectorTests(TestCase):
    """Verify T-75 eligibility and no redundant provider calls; HTTP=0."""

    def setUp(self):
        from types import SimpleNamespace
        from django.utils import timezone
        self.now = timezone.now()
        home = Team.objects.create(name="Home Native")
        away = Team.objects.create(name="Away Native")
        competition = Tournament.objects.create(name="Live Coverage Test")
        season = Season.objects.create(tournament=competition, name="2026/27")
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=competition,
            season=season, start_timestamp=self.now + timedelta(minutes=25),
            status="scheduled",
        )
        self.link = SimpleNamespace(
            match=self.match, match_id=self.match.pk,
            external_id="1234567",
        )

    def due(self, at=None):
        from data_collector.api_football.live_all_service import (
            _prematch_lineup_due,
        )
        with patch(
            "data_collector.api_football.live_all_service._latest_live_provider_fetches",
            return_value={},
        ):
            return _prematch_lineup_due([self.link], at or self.now)

    def test_first_pre_match_call_only_inside_seventy_five_minute_window(self):
        self.assertIs(self.due(), self.link)
        for minutes, expected_due in ((31, True), (75, True), (76, False)):
            with self.subTest(minutes=minutes):
                self.match.start_timestamp = self.now + timedelta(minutes=minutes)
                self.match.save(update_fields=["start_timestamp"])
                if expected_due:
                    self.assertIs(self.due(), self.link)
                else:
                    self.assertIsNone(self.due())
        self.match.start_timestamp = self.now - timedelta(minutes=1)
        self.match.save(update_fields=["start_timestamp"])
        self.assertIsNone(self.due())
        self.match.start_timestamp = self.now + timedelta(minutes=15)
        self.match.status = "finished"
        self.match.save(update_fields=["start_timestamp", "status"])
        self.assertIsNone(self.due())

    def test_partial_xi_never_masquerades_as_full_and_has_ten_min_cooldown(self):
        raw = RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="lineups",
            data={"response": [
                {"team": {"id": 101}, "startXI": [
                    {"player": {"id": 11, "name": "Home Star"}}
                ]},
            ]},
        )
        RawMatchData.objects.filter(pk=raw.pk).update(fetched_at=self.now)
        self.assertIsNone(self.due())
        RawMatchData.objects.filter(pk=raw.pk).update(
            fetched_at=self.now - timedelta(minutes=11),
        )
        self.assertIs(self.due(), self.link)

    def test_both_confirmed_starting_xis_stop_prematch_requests(self):
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="lineups",
            data={"response": [
                {"team": {"id": 101}, "startXI": [
                    {"player": {"id": 11, "name": "Home"}} for _ in range(11)
                ]},
                {"team": {"id": 202}, "startXI": [
                    {"player": {"id": 22, "name": "Away"}} for _ in range(11)
                ]},
            ]},
        )
        self.assertIsNone(self.due())

    def test_live_cycle_fetches_verified_t_minus_30_xi_without_active_match(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from football.models import ExternalMatchId, ExternalProvider
        from provider_data.models import ObservationPhase, ProviderRawSnapshot
        from data_collector.api_football.live_all_service import run_live_all

        ExternalMatchId.objects.create(
            provider=ExternalProvider.API_FOOTBALL,
            external_id=self.link.external_id, match=self.match,
        )
        collector = MagicMock()
        # The real collector exposes an integer BATCH_SIZE; plain MagicMock
        # would make min(collector.BATCH_SIZE, 20) fail before any HTTP.
        collector.BATCH_SIZE = 20
        collector.quota_available.return_value = True
        collector.client.quota.consumer = "match_center"
        collector.client.request_count = 0
        collector.client.daily_remaining = 600
        packet = {"response": [
            {"team": {"id": 101}, "startXI": [{"player": {"id": 11}}]},
            {"team": {"id": 202}, "startXI": [{"player": {"id": 22}}]},
        ]}

        def request(endpoint, params, *, use_cache):
            self.assertEqual(endpoint, "fixtures/lineups")
            self.assertEqual(params, {"fixture": self.link.external_id})
            self.assertFalse(use_cache)
            collector.client.request_count += 1
            return packet

        collector._request.side_effect = request
        day = SimpleNamespace(
            day="2026-10-17", peak_simultaneous=5, fixtures=10,
            busy_slots=12,
        )
        capacity = SimpleNamespace(
            today=day, tomorrow=day, remaining_calls=600,
            heartbeat_minutes=2, reserved_heartbeats=110,
            details_allowed=True,
        )
        with (
            patch(
                "data_collector.api_football.live_all_service.GlobalApiFootballCollector",
                return_value=collector,
            ),
            patch(
                "data_collector.api_football.live_all_service.plan_capacity",
                return_value=capacity,
            ),
            patch(
                "data_collector.api_football.live_all_service.linked_fixture_rows",
                return_value=[],
            ),
            patch(
                "data_collector.api_football.live_all_service._detail_budget_allows",
                return_value=True,
            ),
        ):
            run_live_all(
                links=[self.link], now=self.now,
                options={
                    "max_requests": 3, "request_interval": 0,
                    "daily_reserve": 500, "max_fixtures": 20,
                },
                final_statuses=("finished", "cancelled"),
                log=lambda *_: None,
            )
        self.assertEqual(collector.client.request_count, 1)
        self.assertEqual(
            ProviderRawSnapshot.objects.filter(
                collector_version="match_center_prematch_xi_v2",
                phase=ObservationPhase.PREMATCH,
            ).count(), 1,
        )
        collector._store_raw.assert_called_once_with(
            self.match, RawMatchData.DataType.LINEUPS, packet,
        )

    def test_prematch_raw_observation_has_verified_identity_and_phase(self):
        from football.models import ExternalMatchId, ExternalProvider
        from provider_data.live_observations import record_live_observation
        from provider_data.models import ObservationPhase, ProviderCapabilityCode

        ExternalMatchId.objects.create(
            provider=ExternalProvider.API_FOOTBALL,
            external_id=self.link.external_id, match=self.match,
        )
        row = record_live_observation(
            provider_slug="api_football", provider_name="API-Football",
            match=self.match, external_match_id=self.link.external_id,
            capability=ProviderCapabilityCode.LINEUPS,
            endpoint="fixtures/lineups",
            parameters={"fixture": self.link.external_id},
            payload={"response": []},
            collector_version="match_center_prematch_xi_v1",
            phase=ObservationPhase.PREMATCH,
        )
        self.assertEqual(row.phase, ObservationPhase.PREMATCH)
        self.assertEqual(row.metadata["canonical_match_id"], self.match.pk)
        self.assertEqual(row.semantic_status, "empty")

    def test_negative_http_receipt_prevents_immediate_retry(self):
        from data_collector.api_football.live_all_service import (
            _prematch_lineup_due,
        )
        with patch(
            "data_collector.api_football.live_all_service._latest_live_provider_fetches",
            return_value={self.match.pk: self.now},
        ):
            self.assertIsNone(_prematch_lineup_due([self.link], self.now))

